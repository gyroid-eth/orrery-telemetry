from concurrent.futures import ThreadPoolExecutor
import copy
import threading

import pytest
from dashboard.mobile_projection import SnapshotStore, project_agents, project_graph, project_mail


@pytest.mark.parametrize('program,terminal,expected', [
    ('orrery-dot', False, True), ('orrery-muse', None, True),
    ('orrery-dot', True, False), ('orrery-muse', True, False),
    ('claude', False, False), ('codex', None, False), ('dsh', False, False),
    ('hermes', False, False), ('antigravity', False, False),
])
def test_only_mail_programs_without_a_terminal_use_mail(program, terminal, expected):
    agent = dict(name='Sample', program=program, provider='dot', running=False)
    if terminal is not None:
        agent['terminal'] = terminal
    row, = project_agents({'agents': [agent]})
    assert row.get('mail_only', False) is expected


def test_roster_launch_is_only_a_live_digest():
    from dashboard.server import _mobile_roster_row

    for live, value in [(True, 'a'*64), (False, 'b'*64), (True, 'invalid'), (True, None)]:
        agent = dict(name='Sample', running=live, session_action_revision=value)
        mobile = _mobile_roster_row(agent)
        if not live:
            assert 'session_action_revision' not in mobile
        row, = project_agents({'agents': [mobile]})
        assert row.get('launch_revision') == ('a'*64 if live and value == 'a'*64 else None)


def test_phone_projects_open_code_go_provider_for_graph_and_list():
    agents = [dict(name='ProbeCurie', provider='opencode-go', program='dsh', model='deepseek-v4.1-flash'),
              dict(name='ProbeNewton', provider='opencode-go', program='hermes', model='gpt-6-luna')]
    for rows in (project_agents({'agents': agents}), project_graph({'nodes': agents, 'spawn': []})['nodes']):
        assert [row['provider'] for row in rows] == ['opencode-go', 'opencode-go']


@pytest.mark.parametrize('role', [None, 42, {}, '', '  ', 'Review\nprivate', 'Review\x00private'])
def test_invalid_role_is_not_guessed_or_forwarded(role):
    from dashboard.mobile_projection import project_agent
    assert 'role' not in project_agent(dict(name='Alpha', annot=dict(role=role, task='private')))


def test_only_the_bounded_display_role_is_projected():
    from dashboard.mobile_projection import project_agent
    row=project_agent(dict(name='Alpha', annot=dict(role='  '+'R'*50+'  ', task='private',group='private')))
    assert row['role']=='R'*40 and 'annot' not in row and 'task' not in row and 'group' not in row


def test_running_tool_permissions_and_unknown_reasons_are_closed_values():
    from dashboard.agent_process import PROCESS_INCOMPLETE
    from dashboard.mobile_projection import project_agent

    row = dict(name='Alpha', running=True, computer_use='off', browser_use=None,
               browser_use_reason=PROCESS_INCOMPLETE, permission_source='process')
    projected = project_agent(row)
    assert projected['computer_use'] == 'off'
    assert 'browser_use' not in projected
    assert projected['browser_use_reason'] == PROCESS_INCOMPLETE
    assert 'permission_source' not in projected
    assert 'computer_use' not in project_agent(dict(row, running=False))
    assert 'browser_use_reason' not in project_agent(dict(row, browser_use=True))
    assert 'browser_use_reason' not in project_agent(dict(row, browser_use_reason='untrusted argv'))
    assert 'browser_use_reason' not in project_agent(dict(row, permission_source=None))
    for invalid in (None, 'Control', 1, {'mode': 'control'}):
        assert 'computer_use' not in project_agent(dict(row, computer_use=invalid))


def test_mobile_exposes_only_fixed_antigravity_launch_reasons():
    from dashboard.agent_card import AGY_BROWSER_UNRECORDED
    from dashboard.mobile_projection import project_agent

    row = dict(name='Alpha', running=True, computer_use='view', computer_use_source='relay', browser_use=None,
               browser_use_reason=AGY_BROWSER_UNRECORDED, permission_source='launch')
    projected = project_agent(row)
    assert projected['computer_use'] == 'view'
    assert projected['computer_use_source'] == 'relay'
    assert projected['browser_use_reason'] == AGY_BROWSER_UNRECORDED
    assert 'browser_use_reason' not in project_agent(dict(row, browser_use_reason='private argv'))
    assert 'browser_use_reason' not in project_agent(dict(row, running=False))
    assert 'computer_use_source' not in project_agent(dict(row, computer_use_source='fixture string'))
    assert 'computer_use_source' not in project_agent(dict(row, running=False))
    assert project_agent(dict(row, browser_use=False, browser_use_source='launch'))['browser_use_source'] == 'launch'
    assert 'browser_use_source' not in project_agent(dict(row, browser_use_source='launch'))

def test_working_duration_is_only_the_current_upstream_display():
    from dashboard.mobile_projection import project_agent
    raw = dict(name='SampleAgent', running=True, state='run', act_state='work', work_disp='2m05s')
    assert project_agent(raw)['work_disp'] == '2m05s'
    for invalid in (None, '', 'made up', '2m05s\nprivate', '9'*100, 123):
        assert 'work_disp' not in project_agent({**raw, 'work_disp': invalid})
    for state in ('wait', 'ask', 'question'):
        assert 'work_disp' not in project_agent({**raw, 'act_state': state})
    assert 'work_disp' not in project_agent({**raw, 'running': False})


def test_fresh_identity_projection_and_same_name_instance_change_do_not_merge():
    from uuid import uuid4
    data=inputs();clock=[100.0]
    first=uuid4().hex;second=uuid4().hex
    data['agents']['agents'][0].update(mail_instance_id=first,mail_agent_id=7)
    projected=project_agents(data['agents'])[0]
    assert projected['mail_instance_id']==first and projected['mail_agent_id']==7
    assert 'registration_token' not in projected
    store=SnapshotStore(lambda key:data[key],clock=lambda:clock[0])
    assert store.snapshot()['agents'][0]['mail_instance_id']==first
    clock[0]+=11;data['agents']['agents'][0]['act_state']='wait';store.snapshot()
    assert len(store._states)==1
    clock[0]+=11;data['agents']['agents'][0].update(mail_instance_id=second,act_state='work')
    changed=store.snapshot()
    assert changed['agents'][0]['mail_instance_id']==second and not changed['timeline']['states']
    assert changed['graph']['edges']==[] and changed['graph']['spawn']==[] and changed['timeline']['mail']==[]
    assert changed['sources']['mail']['status']=='unavailable'
    duplicate=copy.deepcopy(data['agents']['agents'][0]);duplicate['mail_agent_id']=8
    data['agents']['agents'].append(duplicate)
    assert len(project_agents(data['agents']))==2
    clock[0]+=11
    assert len(store.snapshot()['agents'])==2
    duplicate['mail_agent_id']=True
    degraded=project_agents({'agents':[duplicate]})[0]
    assert 'mail_instance_id' not in degraded and 'mail_agent_id' not in degraded


def test_content_store_cannot_resolve_a_never_issued_event():
    from dashboard import mobile_projection as projection
    class Source:
        def message(self,*args):pytest.fail('unissued event must not read content or revision')
    store=projection.MobileMailStore(Source(),clock=lambda:100)
    try:
        with pytest.raises(LookupError):store.message('day','a'*32)
        assert store.progress()['status']=='idle'
    finally:store.close()


def inputs():
    agent = {'name': 'Alpha', 'provider': 'openai', 'model': 'gpt-fixture',
             'last_active':90,
             'running': True, 'state': 'run', 'act_state': 'work', 'ctx_used': 20,
             'task': 'PRIVATE-TASK', 'live': 'PRIVATE-PANE', 'transcript_path': '/private/file',
             'annot': {'role': 'Reviewer', 'task': 'PRIVATE-TASK', 'group': 'PRIVATE-GROUP'}, 'provider_stall': {'error': 'PRIVATE-ERROR'}}
    return {'agents': {'agents': [agent]},
            'graph': {'nodes': [agent], 'spawn': [], 'edges': [{'kind':'bcc','source':'Alpha','target':'Secret','count':10}]},
            'mail:day': {'status':'available','window':'day','scope':'b'*32,'next_cursor':None,'edges':[], 'events':[],
                         'events_truncated':False,'edges_truncated':False,'degraded':False},
            'mail:all': {'status':'available','window':'all','scope':'b'*32,'next_cursor':None,'edges':[], 'events':[],
                         'events_truncated':False,'edges_truncated':False,'degraded':False}}


def test_fresh_graph_mail_ids_and_old_epoch_cannot_attach_to_same_name():
    from uuid import uuid4
    from dashboard.mobile_projection import project_graph, checked_content
    instance=uuid4().hex;other=uuid4().hex;clock=[100.0]
    data=inputs();agent=data['agents']['agents'][0]
    agent.update(mail_instance_id=instance,mail_agent_id=7)
    second={**agent,'mail_agent_id':8}
    data['agents'].update(mail_instance_id=instance,agents=[agent,second])
    identity=dict(mail_instance_id=instance,source_agent_id=7,target_agent_id=8)
    edge=dict(source='Alpha',target='Alpha',kind='to',count=1,last_ts=90,**identity)
    event=dict(source='Alpha',target='Alpha',kind='to',count=1,event_at=90,key='a'*32,**identity)
    data['graph'].update(mail_instance_id=instance,nodes=[agent,second],spawn=[edge])
    data['mail:day'].update(mail_instance_id=instance,edges=[edge],events=[event])
    assert project_graph(data['graph'])['spawn'][0]['target_agent_id']==8
    store=SnapshotStore(lambda k:data[k],clock=lambda:clock[0])
    first=store.snapshot()
    assert len(first['agents'])==2 and first['graph']['edges'][0]['target_agent_id']==8
    assert first['timeline']['mail'][0]['source_agent_id']==7
    # A same-name target with another A does not cover an old delivery.
    second['mail_agent_id']=9;clock[0]+=11
    assert not store.snapshot()['graph']['edges']
    # A new I invalidates the previously fetched graph/Mail, even empty roster.
    data['agents'].update(mail_instance_id=other,agents=[]);clock[0]+=11
    changed=store.snapshot()
    assert not changed['agents'] and not changed['timeline']['mail'] and not changed['graph']['spawn']
    assert changed['sources']['mail']['status']=='unavailable'
    with pytest.raises(ValueError):project_mail({**data['mail:day'],'mail_instance_id':other},'day')
    content=dict(scope='b'*32,event=event,fingerprint='c'*32,revision='d'*32,
                 subject='subject',body='body',subject_truncated=False,body_truncated=False)
    assert checked_content(content)['event']['mail_instance_id']==instance


def test_projection_omits_private_fields_and_unknown_is_not_zero():
    data = inputs()
    clock = [100.0]
    store = SnapshotStore(lambda key: data[key], clock=lambda: clock[0])
    first = store.snapshot()
    text = str(first)
    assert 'PRIVATE' not in text and '/private' not in text and 'bcc' not in text
    assert first['agents'][0]['ctx_used'] == 20
    assert first['agents'][0]['role'] == 'Reviewer'
    assert 'annot' not in first['agents'][0]
    assert first['agents'][0]['context_sampled_at'] is None
    assert first['quota'] == {'status':'unavailable'}
    assert first['timeline']['states'] == []
    data['agents']['agents'][0]['ctx_used'] = None
    data['agents']['agents'][0]['act_state'] = 'wait'
    clock[0] += 11
    second = store.snapshot()
    assert second['agents'][0]['ctx_used'] is None
    assert second['timeline']['states'][0]['from'] == 'work'
    assert second['timeline']['states'][0]['to'] == 'wait'
    assert second['timeline']['states'][0]['event_at'] is None


def test_failed_poll_retains_stale_values_without_state_events():
    data=inputs(); clock=[100.0]; fail=[False]; calls=[]
    def fetch(key):
        calls.append(key)
        if fail[0]:raise OSError('PRIVATE-ERROR')
        return data[key]
    store=SnapshotStore(fetch,clock=lambda:clock[0]); first=store.snapshot()
    store.snapshot(); assert len(calls)==3
    fail[0]=True;clock[0]+=11; second=store.snapshot()
    assert second['agents']==first['agents']
    assert second['sources']['agents']['status']=='stale'
    assert second['sources']['agents']['observed_at']==100
    assert second['timeline']['states']==[]
    assert 'PRIVATE' not in str(second)
    fresh=SnapshotStore(fetch,clock=lambda:clock[0]).snapshot()
    assert all(v['status']=='unavailable' for v in fresh['sources'].values())
    assert fresh['agents']==[]


class AgentReadAborted(BaseException):
    pass


@pytest.mark.parametrize('exception_type', [RuntimeError, AgentReadAborted])
def test_unexpected_agents_failure_propagates_and_marks_retained_roster_stale(exception_type):
    data = inputs()
    clock = [100]
    failure = exception_type('fixture read failed')
    failed_workers = []

    def fetch(key):
        if key == 'agents' and clock[0] == 111:
            failed_workers.append(threading.current_thread())
            raise failure
        return data[key]

    store = SnapshotStore(fetch, clock=lambda: clock[0])
    published = {window: store.snapshot(window) for window in ('day', 'all')}
    assert published['day']['sources']['agents']['status'] == 'available'

    clock[0] = 111
    with pytest.raises(exception_type) as raised:
        store.snapshot()
    assert raised.value is failure
    assert len(failed_workers) == 1 and not failed_workers[0].is_alive()
    assert not store._lock.locked()

    clock[0] = 112
    expected = dict(status='stale', observed_at=100, age_seconds=12, error='upstream_unavailable')
    with store._lock:
        for window, prior in published.items():
            cached = store.snapshot(window)
            assert cached['refreshing'] is True
            assert cached['agents'] == prior['agents']
            assert cached['sources']['agents'] == expected

    snapshot = store.snapshot()
    assert 'refreshing' not in snapshot
    assert snapshot['agents'] == published['day']['agents']
    assert snapshot['sources']['agents'] == expected


@pytest.mark.parametrize('foreground_key', ['graph', 'mail:day'])
@pytest.mark.parametrize('foreground_type, roster_type', [
    (RuntimeError, AgentReadAborted), (RuntimeError, None), (OSError, AgentReadAborted),
    (RuntimeError, OSError), (AgentReadAborted, OSError),
])
def test_overlapping_source_outcomes_are_published_before_propagating_errors(
        foreground_key, foreground_type, roster_type):
    data = inputs()
    clock = [100]
    started, release = threading.Event(), threading.Event()
    roster_threads = []
    foreground_error = foreground_type('fixture foreground read failed')
    roster_error = roster_type('fixture roster read failed') if roster_type else None

    def fetch(key):
        if clock[0] == 111:
            if key == 'agents':
                roster_threads.append(threading.current_thread())
                started.set()
                assert release.wait(5)
                if roster_error is not None:
                    raise roster_error
            elif key == foreground_key:
                assert started.wait(5)
                release.set()
                raise foreground_error
        return data[key]

    store = SnapshotStore(fetch, clock=lambda: clock[0])
    for window in ('day', 'all'):
        store.snapshot(window)
    clock[0] = 111
    data['agents']['agents'][0]['act_state'] = 'wait'
    primary = roster_error if foreground_type is OSError else foreground_error
    with pytest.raises(type(primary)) as raised:
        store.snapshot('day')
    assert raised.value is primary
    if primary is foreground_error and roster_error is not None:
        assert raised.value.__cause__ is roster_error
    assert len(roster_threads) == 1 and not roster_threads[0].is_alive()
    assert not store._lock.locked()

    clock[0] = 112
    stale = dict(status='stale', observed_at=100, age_seconds=12, error='upstream_unavailable')
    available = dict(status='available', observed_at=111, age_seconds=1, error=None)
    roster_fails = roster_error is not None
    with store._lock:
        for window in ('day', 'all'):
            snapshot = store.snapshot(window)
            assert snapshot['refreshing'] is True
            assert snapshot['sources']['agents'] == (stale if roster_fails else available)
            assert snapshot['agents'][0]['act_state'] == ('work' if roster_fails else 'wait')
            if foreground_key == 'graph':
                assert snapshot['sources']['graph'] == stale
            elif window == 'day':
                assert snapshot['sources']['mail'] == stale
            else:
                assert snapshot['sources']['mail']['status'] == 'available'
    assert store.snapshot('all')['sources']['agents'] == (stale if roster_fails else available)


def test_handled_agents_failure_stales_other_windows_during_next_refresh():
    data = inputs()
    data['mail:15m'] = {**data['mail:day'], 'window': '15m'}
    clock = [100]
    started, release = threading.Event(), threading.Event()

    def fetch(key):
        if key == 'agents' and clock[0] == 111:
            raise OSError('fixture roster read failed')
        if key == 'mail:15m':
            started.set()
            assert release.wait(5)
        return data[key]

    store = SnapshotStore(fetch, clock=lambda: clock[0])
    previous = store.snapshot('all')
    assert previous['sources']['agents']['status'] == 'available'
    clock[0] = 111
    assert store.snapshot('day')['sources']['agents']['status'] == 'stale'

    clock[0] = 112
    with ThreadPoolExecutor(max_workers=1) as worker:
        refreshing = worker.submit(store.snapshot, '15m')
        try:
            assert started.wait(5)
            cached = store.snapshot('all')
            assert cached['refreshing'] is True
            assert cached['agents'] == previous['agents']
            assert cached['sources']['agents'] == dict(
                status='stale', observed_at=100, age_seconds=12, error='upstream_unavailable')
        finally:
            release.set()
        assert refreshing.result(timeout=5)['sources']['agents']['status'] == 'stale'


def test_aborted_new_windows_do_not_retain_mail_parts():
    data = inputs()
    clock = [100]
    fail_roster = False
    mail_reads = []
    edge = dict(source='Alpha', target='Alpha', kind='to', count=1, last_ts=90)

    def fetch(key):
        if key.startswith('mail:'):
            mail_reads.append(key[5:])
            return {**data['mail:day'], 'window': key[5:], 'edges': [edge]}
        if key == 'agents' and fail_roster:
            raise RuntimeError('fixture roster read failed')
        return data[key]

    store = SnapshotStore(fetch, clock=lambda: clock[0])
    published = ['day', 'all', '15m', 'm15']
    for window in published:
        assert store.snapshot(window)['graph']['edges'] == [edge]

    fail_roster = True
    aborted = [f'm{minutes}' for minutes in range(30, 150, 15)]
    retained_counts = []
    for window in aborted:
        clock[0] += 11
        with pytest.raises(RuntimeError, match='fixture roster read failed'):
            store.snapshot(window)
        retained_counts.append(len(store._parts))

    assert mail_reads == published + aborted
    assert list(store._published) == published
    fail_roster = False
    for window in ('m150', 'm165'):
        clock[0] += 11
        assert store.snapshot(window)['sources']['mail']['status'] == 'available'
        retained_counts.append(len(store._parts))

    assert max(retained_counts) == 6
    assert set(store._parts) == {'agents', 'graph', 'mail:15m', 'mail:m15', 'mail:m150', 'mail:m165'}


def test_composition_error_rolls_back_roster_and_recovers_on_the_next_poll(monkeypatch):
    data = inputs()
    clock = [89]
    roster_reads = []

    def fetch(key):
        if key == 'agents':
            roster_reads.append(clock[0])
        if key == 'graph' and clock[0] == 111:
            raise OSError('fixture graph read failed')
        if key.startswith('mail:'):
            return {**data['mail:day'], 'window': key[5:]}
        return data[key]

    store = SnapshotStore(fetch, clock=lambda: clock[0])
    store.snapshot('day')
    clock[0] = 100
    data['agents']['agents'][0]['act_state'] = 'wait'
    published = {window: store.snapshot(window) for window in ('day', 'all', '15m', 'm15')}
    roster = copy.deepcopy(store._parts['agents']['value'])
    assert published['day']['timeline']['states'][0]['to'] == 'wait'
    original_compose = store._compose

    def failing_compose(window, now):
        if clock[0] == 111:
            raise RuntimeError('fixture composition failed')
        return original_compose(window, now)

    monkeypatch.setattr(store, '_compose', failing_compose)
    data['agents']['agents'][0]['act_state'] = 'work'
    clock[0] = 111
    with pytest.raises(RuntimeError, match='fixture composition failed'):
        store.snapshot('m30')
    assert not store._lock.locked()
    assert list(store._published) == list(published)
    part = store._parts['agents']
    assert part['value'] == roster
    assert (part['attempted'], part['observed'], part['error']) == (111, 100, 'upstream_unavailable')

    clock[0] = 112
    with store._lock:
        for window, prior in published.items():
            expected = copy.deepcopy(prior)
            expected['refreshing'] = True
            for source in expected['sources'].values():
                source['age_seconds'] = 12
            for source in ('agents', 'graph'):
                expected['sources'][source].update(status='stale', error='upstream_unavailable')
            assert store.snapshot(window) == expected
    assert 'mail:m30' not in store._parts

    recovered = store.snapshot('all')
    assert roster_reads == [89, 100, 111, 112]
    assert recovered['sources']['agents'] == dict(
        status='available', observed_at=112, age_seconds=0, error=None)
    assert recovered['sources']['graph'] == dict(
        status='stale', observed_at=100, age_seconds=12, error='upstream_unavailable')
    assert [agent['name'] for agent in recovered['agents']] == ['Alpha']
    assert recovered['agents'][0]['act_state'] == 'work'
    assert [(event['from'], event['to']) for event in recovered['timeline']['states']] == [
        ('wait', 'work'), ('work', 'wait')]
    with store._lock:
        for window, prior in published.items():
            cached = store.snapshot(window)
            assert cached['agents'] == recovered['agents']
            assert cached['timeline']['states'] == recovered['timeline']['states']
            assert cached['sources']['agents'] == recovered['sources']['agents']
            expected_mail_time = 112 if window == 'all' else prior['sources']['mail']['observed_at']
            assert cached['sources']['mail']['observed_at'] == expected_mail_time


def test_stopped_agent_cannot_keep_work_or_context():
    raw=inputs()['agents'];raw['agents'][0]['running']=False
    row=project_agents(raw)[0]
    assert row['act_state']=='' and row['ctx_used'] is None and row['state']=='gone'


def test_running_agent_projects_bounded_decode_fields():
    from dashboard.mobile_projection import project_agent
    raw=dict(name='Alpha',running=True,act_state='work',decode_tps=120,decode_avg_tps=95,
             decode_active=True,decode_estimated=True,decode_source='stream',decode_at=123)
    row=project_agent(raw)
    assert row['decode_tps']==120 and row['decode_avg_tps']==95
    assert row['decode_active'] is True and row['decode_estimated'] is True
    assert 'decode_source' not in row and 'decode_at' not in row
    # Optional average and estimate are omitted when not valid/public.
    lean=project_agent(dict(raw,decode_avg_tps=None,decode_estimated=False,decode_active=False))
    assert lean['decode_tps']==120 and lean['decode_active'] is False
    assert 'decode_avg_tps' not in lean and 'decode_estimated' not in lean


@pytest.mark.parametrize('value',[None,'120',True,False,float('nan'),float('inf'),0,-1,0.09,5000.1])
def test_invalid_decode_speed_is_never_forwarded(value):
    from dashboard.mobile_projection import project_agent
    raw=dict(name='Alpha',running=True,act_state='work',decode_tps=value,decode_avg_tps=95,
             decode_active=True,decode_estimated=True)
    row=project_agent(raw)
    assert not any(key.startswith('decode_') for key in row), row


def test_oversized_decode_values_are_omitted():
    from dashboard.mobile_projection import project_agent
    raw = dict(name='Alpha', running=True, act_state='work',
               decode_tps=10**400, decode_avg_tps=10**400, decode_active=True)
    assert not any(key.startswith('decode_') for key in project_agent(raw))
    row = project_agent(dict(raw, decode_tps=120))
    assert row['decode_tps'] == 120 and row['decode_active'] is True
    assert 'decode_avg_tps' not in row


def test_decode_fields_are_absent_when_stopped_or_retired():
    from dashboard.mobile_projection import project_agent
    raw=dict(name='Alpha',running=True,act_state='work',decode_tps=120,decode_avg_tps=95,
             decode_active=True,decode_estimated=True)
    for stopped in (dict(raw,running=False), dict(raw,running=False,state='finished'),
                    dict(raw,running=True,retired=True), dict(raw,running=True,category='retired')):
        assert not any(key.startswith('decode_') for key in project_agent(stopped))


def test_compose_carries_decode_fields_into_the_snapshot():
    data=inputs();clock=[100.0]
    data['agents']['agents'][0].update(decode_tps=64,decode_avg_tps=60,decode_active=True,
                                      decode_estimated=True,decode_at=100.0)
    data['graph']['nodes']=data['agents']['agents']
    store=SnapshotStore(lambda key:data[key],clock=lambda:clock[0])
    agent=store.snapshot()['agents'][0]
    assert (agent['decode_tps'],agent['decode_avg_tps'])==(64,60)
    assert agent['decode_active'] is True and agent['decode_estimated'] is True
    assert 'decode_at' not in agent
    clock[0]+=11
    data['agents']['agents'][0].update(running=False,decode_tps=900)
    stopped=store.snapshot()['agents'][0]
    assert not any(key.startswith('decode_') for key in stopped)


@pytest.mark.parametrize('source', ['agents', 'graph'])
def test_stale_snapshot_expires_decode_without_dropping_the_working_agent(source):
    data = inputs()
    clock = [140.0]
    row = data['agents']['agents'][0]
    row.update(decode_tps=800, decode_avg_tps=700, decode_active=False,
               decode_estimated=True, decode_at=100.0)
    if source == 'graph':
        data['agents']['agents'] = []

    def fetch(key):
        if clock[0] > 140 and key in {'agents', 'graph'}:
            raise OSError('roster unavailable')
        return data[key]

    store = SnapshotStore(fetch, clock=lambda: clock[0])
    assert store.snapshot()['agents'][0]['decode_tps'] == 800

    clock[0] = 400.0
    boundary = store.snapshot()
    assert boundary['sources'][source]['status'] == 'stale'
    assert boundary['agents'][0]['decode_tps'] == 800
    assert 'decode_at' not in boundary['agents'][0]

    clock[0] = 400.001
    with store._lock:
        pending = store.snapshot()
    assert pending['refreshing'] is True
    for snapshot in (pending, store.snapshot()):
        assert snapshot['sources'][source]['status'] == 'stale'
        agent = snapshot['agents'][0]
        assert agent['running'] is True and agent['act_state'] == 'work'
        assert not any(key.startswith('decode_') for key in agent)


@pytest.mark.parametrize('decode_at', [None, float('nan'), '99', 101])
def test_snapshot_requires_a_valid_decode_measurement_time(decode_at):
    data = inputs()
    data['agents']['agents'][0].update(decode_tps=800, decode_at=decode_at)
    agent = SnapshotStore(lambda key: data[key], clock=lambda: 100).snapshot()['agents'][0]
    assert 'decode_tps' not in agent


def test_real_roster_category_without_graph_state_remains_running():
    raw=inputs()['agents'];del raw['agents'][0]['state']
    assert project_agents(raw)[0]['state']=='run'


def test_concurrent_poll_does_not_repeat_or_iterate_partial_refresh():
    started, release, mail_read = threading.Event(), threading.Event(), threading.Event()
    data = inputs()
    calls = []

    def fetch(key):
        calls.append(key)
        if key == 'agents':
            started.set()
            assert release.wait(2)
        if key == 'mail:day':
            mail_read.set()
        return data[key]

    store = SnapshotStore(fetch)
    worker = threading.Thread(target=store.snapshot)
    worker.start()
    try:
        assert started.wait(2)
        assert mail_read.wait(2)
        pending = store.snapshot()
        assert pending['refreshing'] and pending['sources']['agents']['status'] == 'unavailable'
        assert sorted(calls) == ['agents', 'graph', 'mail:day']
    finally:
        release.set()
        worker.join(3)
    assert not worker.is_alive()
    assert store.snapshot()['sources']['agents']['status'] == 'available'
    assert len(calls) == 3


def test_metadata_keys_deduplicate_only_same_delivery_row():
    event={'key':'a'*32,'source':'Alpha','target':'Beta','kind':'to','count':1,'event_at':90}
    raw={**inputs()['mail:all'],'events':[event,copy.deepcopy(event)]}
    assert len(project_mail(raw,'all')['events'])==1
    raw['events'][1]['target']='Gamma'
    with pytest.raises(ValueError,match='conflicting'):
        project_mail(raw,'all')


def test_malformed_names_or_raw_paths_do_not_become_renderer_inputs():
    raw=inputs()['agents'];raw['agents'][0]['model']='/private/model'
    assert project_agents(raw)[0]['model']==''
    raw['agents'][0]['name']='<img-onerror>'
    with pytest.raises(ValueError):project_agents(raw)


@pytest.mark.parametrize('field',['events_truncated','edges_truncated','degraded'])
def test_missing_data_quality_flag_is_not_healthy_false(field):
    raw=inputs()['mail:all'];del raw[field]
    with pytest.raises(ValueError,match='mail_quality'):
        project_mail(raw,'all')


def test_observed_state_history_has_explicit_rolling_limit():
    data=inputs();clock=[100.0]
    store=SnapshotStore(lambda key:data[key],clock=lambda:clock[0])
    assert store.snapshot()['timeline']['states_truncated'] is False
    for i in range(201):
        data['agents']['agents'][0]['act_state']='wait' if i%2==0 else 'work'
        clock[0]+=11;result=store.snapshot()
    assert len(result['timeline']['states'])==200
    assert result['timeline']['states_truncated'] is True
    assert result['timeline']['states'][0]['key']=='state-201'


def test_default_wall_clock_period_filters_union_before_phone_payload():
    now=1792915200
    def agent(name,stamp,**extra):
        return {'name':name,'last_active':stamp,'running':False,**extra}
    roster=[agent('RecentRetired',now-5,retired=True),
            agent('Boundary',now-86400),agent('OldRunning',now-86401,running=True),
            agent('Unknown',None),agent('Future',now+1),agent('ByMail',None),
            agent('Rescued',now-3)]
    roster += [agent('Old'+str(i),now-100000) for i in range(3000)]
    def fetch(key):
        if key=='graph':return {'nodes':roster,'spawn':[{'source':'OldRunning','target':'Boundary'}]}
        if key=='agents':return {'agents':[agent('Rescued',None),agent('UnionOld',now-100000)]}
        return {'status':'available','window':key[5:],'scope':'b'*32,'next_cursor':None,
                'edges':[{'source':'ByMail','target':'Boundary','kind':'to','count':3,'last_ts':now-2}],
                'events':[],'events_truncated':False,'edges_truncated':False,'degraded':False}
    store=SnapshotStore(fetch,clock=lambda:now)
    result=store.snapshot()
    assert result['window']=='day'
    assert {a['name'] for a in result['agents']}=={'RecentRetired','Boundary','ByMail','Rescued'}
    assert result['graph']['spawn']==[] and len(result['graph']['edges'])==1
    assert result['period']['seconds']==86400 and result['period']['activity_unknown']==2
    assert next(a for a in result['agents'] if a['name']=='RecentRetired')['retired'] is True
    assert next(a for a in result['agents'] if a['name']=='Rescued')['last_active']==now-3
    assert len(store.snapshot('all')['agents'])==3008
    assert 'OldRunning' not in {a['name'] for a in store.snapshot('m60')['agents']}


def test_many_slider_periods_have_a_bounded_coherent_snapshot_cache():
    def fetch(key):
        if key=='agents':return {'agents':[]}
        if key=='graph':return {'nodes':[],'spawn':[]}
        return {'status':'available','window':key[5:],'scope':'b'*32,'next_cursor':None,'edges':[],'events':[],
                'events_truncated':False,'edges_truncated':False,'degraded':False}
    store=SnapshotStore(fetch,clock=lambda:1792915200)
    for minutes in range(15,1501,15):
        result=store.snapshot('m'+str(minutes))
        assert result['period']['seconds']==minutes*60
        assert len(store._published)<=4 and len(store._parts)<=6
    assert store.snapshot('m15')['sources']['mail']['status']=='available'


def content_fixture(index=1,*,now=100000,scope='b'*32,body='LITERAL <img src=https://invalid.test/>',revision='c'*32):
    return {'scope':scope,'fingerprint':f'{index:032x}','revision':revision,
            'event':{'key':f'{index:032x}','source':'Alpha','target':'Beta','kind':'to','count':1,'event_at':now-1},
            'subject':'SUBJECT','body':body,'subject_truncated':False,'body_truncated':False}


def issued_snapshot(items,window='day'):
    return {'window':window,'sources':{'mail':{'status':'available'}},
            'timeline':{'scope':'b'*32,'mail':[x['event'] for x in items],'next_cursor':None}}


def test_body_cache_revalidates_each_tap_deduplicates_recipients_and_ages_out():
    from dashboard.mobile_projection import MobileMailStore
    clock=[100000];first=content_fixture();second=copy.deepcopy(first);second['event']['key']='d'*32;second['event']['target']='Gamma';second['event']['kind']='cc'
    class Source:
        failed=False
        def __init__(self):self.calls=[];self.items={x['event']['key']:x for x in (first,second)}
        def message(self,window,key,mode):
            self.calls.append((key,mode))
            if self.failed:raise LookupError('deleted')
            row=copy.deepcopy(self.items[key])
            if mode=='revision':
                for k in ('subject','body','subject_truncated','body_truncated'):row.pop(k)
            return row
    source=Source();store=MobileMailStore(source,clock=lambda:clock[0]);store.observe(issued_snapshot([first,second]))
    try:
        assert store.message('day',first['event']['key'])['body']==first['body']
        assert store.message('day',second['event']['key'])['event']==second['event']
        assert len(store._cache)==1 and [mode for _,mode in source.calls]==['revision','content','revision']
        source.items[first['event']['key']]['body']='UPDATED';source.items[first['event']['key']]['revision']='e'*32
        assert store.message('day',first['event']['key'])['body']=='UPDATED'
        source.failed=True
        with pytest.raises(LookupError):store.message('day',first['event']['key'])
        assert store.progress()['messages']==0
        source.failed=False;clock[0]+=600
        before=list(source.calls)
        with pytest.raises(LookupError):store.message('day',first['event']['key'])
        assert source.calls==before
    finally:store.close()


def test_older_than_cache_detail_and_scope_change_invalidate_all():
    from dashboard.mobile_projection import MobileMailStore
    row=content_fixture(now=100000-86400)
    class Source:
        def message(self,*args):return copy.deepcopy(row)
    store=MobileMailStore(Source(),clock=lambda:100000)
    try:
        store.observe(issued_snapshot([row],'all'))
        assert store.message('all',row['event']['key'])['body']==row['body'] and not store._cache
        changed=issued_snapshot([]);changed['timeline']['scope']='f'*32;store.observe(changed)
        with pytest.raises(LookupError):store.message('all',row['event']['key'])
        assert not store._issued and not store._cache
    finally:store.close()


@pytest.mark.parametrize('count,budget,expected',[(2000,32*1024*1024,'ready'),(2001,32*1024*1024,'partial'),(40,1000,'partial')])
def test_single_worker_2000_ready_vs_count_and_logical_byte_partial(count,budget,expected):
    from dashboard.mobile_projection import MobileMailStore
    class Source:
        def __init__(self):self.calls=[]
        def cache_page(self,cursor):
            start=int(cursor,16) if cursor else 0;self.calls.append(start)
            end=min(start+32,count,2000)
            return {'scope':'b'*32,'items':[content_fixture(i+1) for i in range(start,end)],
                    'complete':end==count,'next_cursor':f'{end:032x}' if end<min(count,2000) else None,
                    'reason':'count_limit' if end==2000 and count>2000 else None}
    source=Source();store=MobileMailStore(source,clock=lambda:100000,budget=budget)
    assert source.calls==[] and store.progress()['status']=='idle'
    store.observe(issued_snapshot([]));assert source.calls==[]
    try:
        store.start_warm();thread=store._thread;store.start_warm();assert store._thread is thread
        # The product sweep budget is120s, not an8s performance contract.
        thread.join(30);assert not thread.is_alive(),(source.calls[-3:],store.progress())
        progress=store.progress()
        assert progress['status']==expected and progress['messages']<=2000 and progress['logical_bytes']<=budget
        actual=sum(len(__import__('json').dumps(x[2],ensure_ascii=False,separators=(',',':')).encode()) for x in store._cache.values())
        assert progress['logical_bytes']==actual
        if count==2000:assert progress['messages']==2000 and len(source.calls)==63
        calls=list(source.calls);store.start_warm();assert source.calls==calls
    finally:store.close()
    assert not store._cache and not store._issued and store._bytes==0


def test_warm_stop_and_scope_generation_cannot_repopulate_late():
    import threading
    from dashboard.mobile_projection import MobileMailStore
    started,release=threading.Event(),threading.Event()
    class Source:
        def cache_page(self,cursor):
            started.set();assert release.wait(2)
            return {'scope':'b'*32,'items':[content_fixture()],'complete':True,'next_cursor':None}
    store=MobileMailStore(Source(),clock=lambda:100000);store.observe(issued_snapshot([]));store.start_warm()
    assert started.wait(1)
    changed=issued_snapshot([]);changed['timeline']['scope']='f'*32;store.observe(changed)
    release.set();store._thread.join(3)
    assert not store._cache and store._scope=='f'*32
    store.close();assert not store._thread.is_alive() and store._closed


def test_sweep_timeout_and_unavailable_are_not_ready(monkeypatch):
    import types,time
    from dashboard import mobile_projection as p
    ticks=iter([0,121]);monkeypatch.setattr(p,'time',types.SimpleNamespace(monotonic=lambda:next(ticks)))
    class Source:
        def cache_page(self,*args):pytest.fail('expired budget must not fetch')
    store=p.MobileMailStore(Source(),clock=lambda:100000);store.observe(issued_snapshot([]));store.start_warm();store._thread.join(3)
    assert store.progress()['status']=='partial' and store.progress()['reason']=='time_limit';store.close()
    monkeypatch.setattr(p,'time',time)
    class Failed:
        def cache_page(self,*args):raise TimeoutError('PRIVATE-ERROR')
    store=p.MobileMailStore(Failed(),clock=lambda:100000);store.observe(issued_snapshot([]));store.start_warm();store._thread.join(3)
    assert store.progress()['status']=='unavailable' and 'PRIVATE' not in str(store.progress());store.close()


def test_current_scope_change_on_tap_expires_issued_keys_and_cached_content():
    from dashboard.mobile_projection import MobileMailStore
    row=content_fixture()
    class Source:
        def message(self,*args):return {**row,'scope':'f'*32}
    store=MobileMailStore(Source(),clock=lambda:100000);store.observe(issued_snapshot([row]))
    try:
        with pytest.raises(LookupError):store.message('day',row['event']['key'])
        assert not store._issued and not store._cache and store._scope is None
    finally:store.close()


@pytest.mark.parametrize('raw',['gpt-6.1-sol','gpt-7-nova-preview2'])
def test_mobile_model_projection_keeps_raw_identifier_after_full_display(raw):
    from dashboard import server
    agent=inputs()['agents']['agents'][0]
    agent.update(model=server._display_model(raw),model_raw=raw)
    assert project_agents({'agents':[agent]})[0]['model']==raw


def test_harness_and_effort_cross_the_projection_only_as_known_values():
    from dashboard.mobile_projection import project_agent
    row=dict(name='Alpha',harness_kind='claude',effort='xhigh')
    projected=project_agent(row)
    assert (projected['harness'],projected['effort'])==('claude','xhigh')
    # The program name is the fallback when no harness kind was recorded.
    assert project_agent(dict(row,harness_kind=None,program='hermes'))['harness']=='hermes'
    assert project_agent(dict(row,harness_kind='claude-code'))['harness']=='claude'
    # A harness with no recorded effort carries no effort at all, not a filler.
    assert 'effort' not in project_agent(dict(row,effort=None))
    assert 'harness' not in project_agent(dict(row,harness_kind=None,program=''))
    for invalid in ('shell','x'*32,'dsh/../sh',' claude','claude ','Claude Code',12,{'k':'claude'},True):
        assert 'harness' not in project_agent(dict(row,harness_kind=invalid))
    for invalid in ('XHigh','','xhigh ','-low','x'*33,3,False,{'k':'xhigh'}):
        assert 'effort' not in project_agent(dict(row,effort=invalid))


@pytest.mark.parametrize('harness,model,effort,count,index', [
    ('claude', 'claude-opus-4-5-20251101', 'xhigh', 5, 3),
    ('claude', 'claude-sonnet-4-6-20260101', 'high', 4, 2),
    ('codex', 'gpt-6-sol', 'xhigh', 6, 3),
    ('antigravity', 'gemini-3-pro', 'high', 4, 2),
    ('dsh', 'deepseek-v4', 'high', 5, 2),
    ('hermes', 'hermes-4-70b', 'high', 5, 2),
])
def test_scrubber_stops_come_from_the_model_ladder(monkeypatch, harness, model, effort, count, index):
    """The thumb sits on the same ladder the header's pips are drawn from."""
    from dashboard import gemini_provider_runtime
    from dashboard.mobile_projection import project_agent
    monkeypatch.setattr(gemini_provider_runtime, '_discover_models', lambda: ())
    projected = project_agent(dict(name='Alpha', harness_kind=harness, model=model, model_raw=model,
                                   effort=effort, running=True))
    assert projected['effort_count'] == count
    assert projected['effort_index'] == index
    # The same ladder, mapped to five pips, is what the header shows.
    pips = 1 + int(index * 4 / (count - 1) + .5)
    assert projected['effort_step'] == pips


def test_browser_mode_crosses_the_projection_with_the_desktop_words():
    from dashboard.mobile_projection import project_agent
    # The permission control's mode is what the desktop card prints.
    row = dict(name='Alpha', running=True, browser_use=True,
               permission_controls={'browser_use': {'mode': 'temporary', 'options': ['off', 'temporary']}})
    assert project_agent(row)['browser_mode'] == 'temporary'
    assert project_agent(dict(row, permission_controls={'browser_use': {'mode': 'personal'}}))['browser_mode'] == 'personal'
    # A recorded launch mode stands in when no control was built.
    assert project_agent(dict(row, permission_controls=None, browser_mode='personal'))['browser_mode'] == 'personal'
    # Browser use off is off, whether or not a mode was recorded.
    assert project_agent(dict(row, permission_controls=None, browser_use=False, browser_mode=None))['browser_mode'] == 'off'
    # Anything outside the three words is dropped, never translated.
    for bad in ('on', 'chrome', 'Personal', '', 1, ['temporary']):
        projected = project_agent(dict(row, permission_controls=None, browser_mode=bad))
        assert 'browser_mode' not in projected, bad
    # Computer use keeps the desktop's own three values and nothing else.
    assert project_agent(dict(row, computer_use='control'))['computer_use'] == 'control'
    assert 'computer_use' not in project_agent(dict(row, computer_use='Control'))


def test_model_display_and_effort_step_cross_as_bounded_values():
    from dashboard.mobile_projection import project_agent
    row=dict(name='Alpha',model='claude-opus-4-5-20251101',model_display='Opus 4.5',
             harness_kind='claude',effort='xhigh')
    projected=project_agent(row)
    assert projected['model']=='claude-opus-4-5-20251101'
    assert projected['model_display']=='Opus 4.5'
    assert projected['effort_step']==4
    # A Claude model has five detents; the pips are those five, in order.
    assert project_agent(dict(row,effort='low'))['effort_step']==1
    assert project_agent(dict(row,effort='medium'))['effort_step']==2
    assert project_agent(dict(row,effort='high'))['effort_step']==3
    assert project_agent(dict(row,effort='max'))['effort_step']==5
    # minimal and ultra are not Claude levels: the value crosses, the pips do not.
    for absent in ('minimal','ultra'):
        projected=project_agent(dict(row,effort=absent))
        assert projected['effort']==absent and 'effort_step' not in projected, absent
    # `none` and `default` are recorded values, not missing ones: they cross as
    # efforts that light no step, and never as "not recorded". They also sit on
    # no detent, so the scrubber has no stop for them.
    for recorded in ('none','default'):
        projected=project_agent(dict(row,effort=recorded))
        assert (projected['effort'],projected['effort_step'])==(recorded,0)
        assert 'effort_index' not in projected and projected['effort_count']==5
    # Codex carries six steps, and its pips follow the desktop formula
    # 1+round(index*4/(n-1)) over that model's list, not a flat five.
    codex=dict(row,harness_kind='codex',model='gpt-5.6-sol')
    assert project_agent(dict(codex,effort='low'))['effort_step']==1
    assert project_agent(dict(codex,effort='medium'))['effort_step']==2
    assert project_agent(dict(codex,effort='high'))['effort_step']==3
    assert project_agent(dict(codex,effort='xhigh'))['effort_step']==3
    assert project_agent(dict(codex,effort='max'))['effort_step']==4
    assert project_agent(dict(codex,effort='ultra'))['effort_step']==5
    # The scrubber's stop and count, per ladder: Claude carries seven, Codex six.
    assert project_agent(dict(row,effort='xhigh'))['effort_index']==3
    assert project_agent(dict(row,effort='xhigh'))['effort_count']==5
    assert 'effort_index' not in project_agent(dict(row,effort='minimal'))
    assert project_agent(dict(codex,effort='xhigh'))['effort_index']==3
    assert project_agent(dict(codex,effort='ultra'))['effort_count']==6
    assert project_agent(dict(codex,effort='ultra'))['effort_index']==5
    assert project_agent(dict(codex,effort='default'))['effort_step']==0
    assert project_agent(dict(codex,effort='none'))['effort_step']==0
    assert 'effort_step' not in project_agent(dict(row,effort=None))
    # Without a recorded display name the raw identifier is the only label.
    assert project_agent(dict(row,model_display=''))['model_display']=='claude-opus-4-5-20251101'
    # A path, a control character or an over-long label is dropped, never trimmed.
    for invalid in ('/Users/someone/model','C:/models/x','Opus\n4','x'*41,' Opus 4.5'):
        projected=project_agent(dict(row,model_display=invalid))
        assert 'model_display' not in projected, invalid


def test_hyphenated_uuid_instance_id_normalizes_and_bad_rows_do_not_drop_roster():
    from dashboard.mobile_projection import normalize_mail_instance_id, project_agent
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    hex_str='4ae7652e8db94382888ba2b966981be8'
    assert normalize_mail_instance_id(uuid_str)==hex_str
    assert normalize_mail_instance_id(hex_str)==hex_str
    for bad in (None,123,True,'',uuid_str.upper(),hex_str.upper(),
                '4ae7652e8db9-4382-888b-a2b966981be8',uuid_str+'\n','g'*32):
        assert normalize_mail_instance_id(bad) is None

    raw={
        'scope_mode':'instance',
        'mail_instance_id':uuid_str,
        'agents':[
            {'name':'Alpha','running':True,'act_state':'work','mail_instance_id':uuid_str,'mail_agent_id':1},
            {'name':'HelperSession','running':True,'mail_instance_id':uuid_str,'mail_agent_id':None},
            {'name':'TunnelSession','running':True,'mail_instance_id':uuid_str},
            {'name':'BrokenUuid','running':True,'mail_instance_id':'NOT-A-UUID','mail_agent_id':2},
            {'name':'BrokenAgentId','running':True,'mail_instance_id':uuid_str,'mail_agent_id':True},
            {'name':'OtherInstance','running':True,'mail_instance_id':'f'*32,'mail_agent_id':3},
        ],
    }
    projected=project_agents(raw)
    by_name={row['name']:row for row in projected}
    assert set(by_name)=={'Alpha','HelperSession','TunnelSession','BrokenUuid','BrokenAgentId','OtherInstance'}
    assert by_name['Alpha']['mail_instance_id']==hex_str and by_name['Alpha']['mail_agent_id']==1
    for non_mail in ('HelperSession','TunnelSession','BrokenUuid','BrokenAgentId','OtherInstance'):
        assert 'mail_instance_id' not in by_name[non_mail]
        assert 'mail_agent_id' not in by_name[non_mail]
    assert project_agent({'name':'Solo','mail_instance_id':uuid_str,'mail_agent_id':9})['mail_instance_id']==hex_str


def test_instance_scoped_snapshot_merges_uuid_agents_with_graph_mail_and_non_mail_sessions():
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    hex_str='4ae7652e8db94382888ba2b966981be8'
    data=inputs()
    clock=[100.0]
    data['agents']={
        'scope_mode':'instance',
        'mail_instance_id':uuid_str,
        'agents':[
            {**data['agents']['agents'][0],'name':'Alpha','last_active':None,
             'mail_instance_id':uuid_str,'mail_agent_id':7},
            {'name':'HelperSession','running':True,'state':'run','last_active':95,
             'mail_instance_id':uuid_str,'mail_agent_id':None},
        ],
    }
    data['graph']={'scope_mode':'instance','mail_instance_id':uuid_str,
                   'nodes':[{'name':'Alpha','last_active':92,'running':True}],'spawn':[]}
    data['mail:day']={
        **data['mail:day'],
        'scope_mode':'instance',
        'mail_instance_id':uuid_str,
        'edges':[{'source':'Alpha','target':'Alpha','kind':'to','count':2,'last_ts':98}],
        'events':[{'key':'a'*32,'source':'Alpha','target':'Alpha','kind':'to','count':1,'event_at':98}],
    }
    store=SnapshotStore(lambda key:data[key],clock=lambda:clock[0])
    first=store.snapshot()
    assert all(source['status']=='available' for source in first['sources'].values())
    by_name={a['name']:a for a in first['agents']}
    assert len(first['agents'])==2 and set(by_name)=={'Alpha','HelperSession'}
    assert by_name['Alpha']['mail_instance_id']==hex_str and by_name['Alpha']['mail_agent_id']==7
    assert by_name['Alpha']['last_active']==98
    assert 'mail_instance_id' not in by_name['HelperSession']
    assert len(first['graph']['edges'])==1 and len(first['timeline']['mail'])==1

    # State transitions persist across polls even when non-Mail rows coexist in the roster.
    clock[0]+=11
    data['agents']['agents'][0]['act_state']='wait'
    second=store.snapshot()
    assert len(second['timeline']['states'])==1 and second['timeline']['states'][0]['to']=='wait'
    clock[0]+=11
    data['agents']['agents'][0]['act_state']='work'
    third=store.snapshot()
    assert len(third['timeline']['states'])==2


def test_fresh_graph_and_mail_accept_hyphenated_uuid_and_normalize_to_hex():
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    hex_str='4ae7652e8db94382888ba2b966981be8'
    agent={'name':'Alpha','last_active':90,'running':True,'mail_instance_id':uuid_str,'mail_agent_id':7}
    edge={'source':'Alpha','target':'Alpha','kind':'to','count':1,'last_ts':90,
          'mail_instance_id':uuid_str,'source_agent_id':7,'target_agent_id':7}
    event={'key':'a'*32,'source':'Alpha','target':'Alpha','kind':'to','count':1,'event_at':90,
           'mail_instance_id':uuid_str,'source_agent_id':7,'target_agent_id':7}
    graph=project_graph({'mail_instance_id':uuid_str,'nodes':[agent],'spawn':[edge]})
    mail=project_mail({**inputs()['mail:day'],'mail_instance_id':uuid_str,'edges':[edge],'events':[event]},'day')
    assert graph['mail_instance_id']==hex_str
    assert graph['nodes'][0]['mail_instance_id']==hex_str
    assert graph['spawn'][0]['mail_instance_id']==hex_str
    assert mail['mail_instance_id']==hex_str
    assert mail['edges'][0]['mail_instance_id']==hex_str
    assert mail['events'][0]['mail_instance_id']==hex_str


def test_duplicate_mail_identity_quarantines_only_colliding_rows():
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    hex_str='4ae7652e8db94382888ba2b966981be8'
    raw={
        'scope_mode':'instance',
        'mail_instance_id':uuid_str,
        'agents':[
            {'name':'Alpha','running':True,'mail_instance_id':uuid_str,'mail_agent_id':7},
            {'name':'Broken','running':True,'mail_instance_id':uuid_str,'mail_agent_id':7},
            {'name':'Beta','running':True,'mail_instance_id':uuid_str,'mail_agent_id':8},
        ],
    }
    by_name={a['name']:a for a in project_agents(raw)}
    assert set(by_name)=={'Alpha','Broken','Beta'}
    assert 'mail_instance_id' not in by_name['Alpha'] and 'mail_agent_id' not in by_name['Alpha']
    assert 'mail_instance_id' not in by_name['Broken'] and 'mail_agent_id' not in by_name['Broken']
    assert by_name['Beta']['mail_instance_id']==hex_str and by_name['Beta']['mail_agent_id']==8

    same_name_collision=project_agents({
        'scope_mode':'instance',
        'mail_instance_id':uuid_str,
        'agents':[
            {'name':'Alpha','running':True,'mail_instance_id':uuid_str,'mail_agent_id':7},
            {'name':'Alpha','running':True,'mail_instance_id':uuid_str,'mail_agent_id':7},
            {'name':'Beta','running':True,'mail_instance_id':uuid_str,'mail_agent_id':8},
        ],
    })
    assert len(same_name_collision)==3
    assert all('mail_instance_id' not in row for row in same_name_collision if row['name']=='Alpha')
    assert next(row for row in same_name_collision if row['name']=='Beta')['mail_agent_id']==8

    with pytest.raises(ValueError,match='duplicate_public_name'):
        project_agents({'agents':[{'name':'Alpha'},{'name':'Alpha'}]})


def test_instance_switch_does_not_overwrite_new_instance_last_active_from_stale_mail_or_graph():
    inst_a='11111111-1111-4111-8111-111111111111'
    inst_b='22222222-2222-4222-8222-222222222222'
    hex_b='22222222222242228222222222222222'
    clock=[100.0]
    fail_mail=[False]
    fail_graph=[False]
    data=inputs()
    data['agents']={
        'scope_mode':'instance',
        'mail_instance_id':inst_a,
        'agents':[{'name':'Alpha','running':True,'act_state':'work','last_active':90,
                   'mail_instance_id':inst_a,'mail_agent_id':1}],
    }
    data['graph']={'scope_mode':'instance','mail_instance_id':inst_a,
                   'nodes':[{'name':'Alpha','running':True,'last_active':92}],'spawn':[]}
    data['mail:day']={
        **data['mail:day'],
        'scope_mode':'instance',
        'mail_instance_id':inst_a,
        'edges':[{'source':'Alpha','target':'Alpha','kind':'to','count':1,'last_ts':99}],
        'events':[{'key':'a'*32,'source':'Alpha','target':'Alpha','kind':'to','count':1,'event_at':99}],
    }

    def fetch(key):
        if key.startswith('mail:') and fail_mail[0]:
            raise OSError('mail unavailable')
        if key=='graph' and fail_graph[0]:
            raise OSError('graph unavailable')
        return data[key]

    store=SnapshotStore(fetch,clock=lambda:clock[0])
    first=store.snapshot('day')
    assert first['agents'][0]['last_active']==99
    assert first['sources']['mail']['status']=='available'

    # Switch to instance B with a lower last_active while Mail refresh fails:
    # cached instance-A Mail must not overwrite instance-B's last_active or leak edges,
    # while instance-B graph with matching DB-verified mail_instance_id stays available.
    clock[0]=111.0
    fail_mail[0]=True
    data['agents']={
        'scope_mode':'instance',
        'mail_instance_id':inst_b,
        'agents':[{'name':'Alpha','running':True,'act_state':'work','last_active':80,
                   'mail_instance_id':inst_b,'mail_agent_id':1}],
    }
    data['graph']={'scope_mode':'instance','mail_instance_id':inst_b,
                   'nodes':[{'name':'Alpha','running':True,'last_active':80}],'spawn':[]}
    switched=store.snapshot('day')
    assert switched['agents'][0]['mail_instance_id']==hex_b
    assert switched['agents'][0]['last_active']==80
    assert switched['graph']['edges']==[] and switched['timeline']['mail']==[]
    assert switched['sources']['mail']['status']=='unavailable'
    assert switched['sources']['graph']['status']=='available'

    # When Mail recovers under instance B, its timestamps apply normally.
    clock[0]=122.0
    fail_mail[0]=False
    data['mail:day']={
        **data['mail:day'],
        'scope_mode':'instance',
        'mail_instance_id':inst_b,
        'edges':[{'source':'Alpha','target':'Alpha','kind':'to','count':1,'last_ts':120}],
        'events':[{'key':'b'*32,'source':'Alpha','target':'Alpha','kind':'to','count':1,'event_at':120}],
    }
    recovered=store.snapshot('day')
    assert recovered['agents'][0]['last_active']==120
    assert recovered['sources']['mail']['status']=='available'
    assert recovered['sources']['graph']['status']=='available'
    assert len(recovered['graph']['edges'])==1


def test_same_poll_instance_switch_and_unknown_instance_do_not_attach_unscoped_graph_or_mail():
    inst_a='11111111-1111-4111-8111-111111111111'
    inst_b='22222222-2222-4222-8222-222222222222'
    hex_a='11111111111141118111111111111111'
    hex_b='22222222222242228222222222222222'

    # 1. Cold start: graph/Mail from instance A + roster from instance B -> zero bleed.
    cold_data=inputs()
    cold_data['agents']={
        'scope_mode':'instance',
        'mail_instance_id':inst_b,
        'agents':[{'name':'Alpha','running':True,'act_state':'work','last_active':80,
                   'mail_instance_id':inst_b,'mail_agent_id':1}],
    }
    cold_data['graph']={'scope_mode':'instance','mail_instance_id':inst_a,
                        'nodes':[{'name':'Alpha','running':True,'last_active':95}],'spawn':[]}
    cold_data['mail:day']={
        **cold_data['mail:day'],
        'scope_mode':'instance','mail_instance_id':inst_a,
        'edges':[{'source':'Alpha','target':'Alpha','kind':'to','count':1,'last_ts':99}],
        'events':[{'key':'a'*32,'source':'Alpha','target':'Alpha','kind':'to','count':1,'event_at':99}],
    }
    cold=SnapshotStore(lambda key:cold_data[key],clock=lambda:100.0).snapshot('day')
    assert cold['agents'][0]['mail_instance_id']==hex_b and cold['agents'][0]['last_active']==80
    assert cold['graph']['edges']==[] and cold['timeline']['mail']==[]
    assert cold['sources']['graph']['status']=='unavailable' and cold['sources']['mail']['status']=='unavailable'

    # 2. Same poll reversed (roster A + graph/Mail B), then roster failure retaining A while B arrives.
    clock=[100.0]
    fail_agents=[False]
    data=inputs()
    data['agents']={
        'scope_mode':'instance',
        'mail_instance_id':inst_a,
        'agents':[{'name':'Alpha','running':True,'act_state':'work','last_active':85,
                   'mail_instance_id':inst_a,'mail_agent_id':1}],
    }
    data['graph']={'scope_mode':'instance','mail_instance_id':inst_a,
                   'nodes':[{'name':'Alpha','running':True,'last_active':86}],'spawn':[]}
    data['mail:day']={
        **data['mail:day'],
        'scope_mode':'instance','mail_instance_id':inst_a,
        'edges':[{'source':'Alpha','target':'Alpha','kind':'to','count':1,'last_ts':88}],
        'events':[{'key':'a'*32,'source':'Alpha','target':'Alpha','kind':'to','count':1,'event_at':88}],
    }
    def fetch(key):
        if key=='agents' and fail_agents[0]:
            raise OSError('agents unavailable')
        return data[key]
    store=SnapshotStore(fetch,clock=lambda:clock[0])
    assert store.snapshot('day')['agents'][0]['last_active']==88

    # Roster stays A while graph/Mail return B in the same poll.
    clock[0]=111.0
    data['graph']={'scope_mode':'instance','mail_instance_id':inst_b,
                   'nodes':[{'name':'Alpha','running':True,'last_active':109}],'spawn':[]}
    data['mail:day']={
        **data['mail:day'],
        'scope_mode':'instance','mail_instance_id':inst_b,
        'edges':[{'source':'Alpha','target':'Alpha','kind':'to','count':1,'last_ts':110}],
        'events':[{'key':'b'*32,'source':'Alpha','target':'Alpha','kind':'to','count':1,'event_at':110}],
    }
    reversed_snap=store.snapshot('day')
    assert reversed_snap['agents'][0]['mail_instance_id']==hex_a and reversed_snap['agents'][0]['last_active']==85
    assert reversed_snap['graph']['edges']==[] and reversed_snap['timeline']['mail']==[]
    assert reversed_snap['sources']['graph']['status']=='unavailable'
    assert reversed_snap['sources']['mail']['status']=='unavailable'

    # Roster fails (retaining A as stale) while graph/Mail still serve B -> still isolated.
    clock[0]=122.0
    fail_agents[0]=True
    stale_snap=store.snapshot('day')
    assert stale_snap['sources']['agents']['status']=='stale'
    assert stale_snap['agents'][0]['mail_instance_id']==hex_a and stale_snap['agents'][0]['last_active']==85
    assert stale_snap['graph']['edges']==[] and stale_snap['timeline']['mail']==[]
    assert stale_snap['sources']['graph']['status']=='unavailable'
    assert stale_snap['sources']['mail']['status']=='unavailable'

    # Unscoped (missing mail_instance_id) graph/Mail under instance-scoped roster -> excluded.
    clock[0]=133.0
    fail_agents[0]=False
    data['graph']={'nodes':[{'name':'Alpha','running':True,'last_active':130}],'spawn':[]}
    data['mail:day']={
        **inputs()['mail:day'],
        'edges':[{'source':'Alpha','target':'Alpha','kind':'to','count':1,'last_ts':131}],
        'events':[{'key':'c'*32,'source':'Alpha','target':'Alpha','kind':'to','count':1,'event_at':131}],
    }
    unscoped_snap=store.snapshot('day')
    assert unscoped_snap['agents'][0]['last_active']==85
    assert unscoped_snap['graph']['edges']==[] and unscoped_snap['timeline']['mail']==[]
    assert unscoped_snap['sources']['graph']['status']=='unavailable'
    assert unscoped_snap['sources']['mail']['status']=='unavailable'

    # Explicit scope_mode=instance with invalid/unknown instance ID on roster -> excluded.
    clock[0]=144.0
    data['agents']={
        'scope_mode':'instance',
        'mail_instance_id':'INVALID-UUID',
        'agents':[{'name':'Alpha','running':True,'act_state':'work','last_active':70,
                   'mail_instance_id':'INVALID-UUID','mail_agent_id':1}],
    }
    unknown=store.snapshot('day')
    assert unknown['agents'][0]['last_active']==70
    assert 'mail_instance_id' not in unknown['agents'][0]
    assert unknown['graph']['edges']==[] and unknown['timeline']['mail']==[]
    assert unknown['sources']['graph']['status']=='unavailable'
    assert unknown['sources']['mail']['status']=='unavailable'


def test_instance_tagged_graph_and_mail_are_excluded_when_roster_is_absent_or_project_scoped():
    inst_a='11111111-1111-4111-8111-111111111111'
    inst_b='22222222-2222-4222-8222-222222222222'

    # 1. Cold start: /api/agents fails (503) while graph returns A and Mail returns B.
    # Neither instance-scoped source may compose without a verified matching roster.
    graph_a={'scope_mode':'instance','mail_instance_id':inst_a,
             'nodes':[{'name':'Alpha','running':True,'last_active':95}],'spawn':[]}
    mail_b={**inputs()['mail:day'],'scope_mode':'instance','mail_instance_id':inst_b,
            'edges':[{'source':'Alpha','target':'Alpha','kind':'to','count':1,'last_ts':99}],
            'events':[{'key':'a'*32,'source':'Alpha','target':'Alpha','kind':'to','count':1,'event_at':99}]}

    def cold_fetch(key):
        if key=='agents':
            raise OSError('agents 503')
        if key=='graph':
            return graph_a
        return mail_b

    cold=SnapshotStore(cold_fetch,clock=lambda:100.0).snapshot('day')
    assert cold['agents']==[] and cold['graph']['edges']==[] and cold['timeline']['mail']==[]
    assert all(src['status']=='unavailable' for src in cold['sources'].values())

    # 2. Pure project roster (instance is None) while graph/Mail declare instances -> excluded.
    project_data={
        'agents':{'scope_mode':'project','agents':[{'name':'Alpha','running':True,'last_active':80}]},
        'graph':graph_a,
        'mail:day':mail_b,
    }
    proj=SnapshotStore(lambda key:project_data[key],clock=lambda:100.0).snapshot('day')
    assert len(proj['agents'])==1 and proj['agents'][0]['last_active']==80
    assert proj['graph']['edges']==[] and proj['timeline']['mail']==[]
    assert proj['sources']['agents']['status']=='available'
    assert proj['sources']['graph']['status']=='unavailable'
    assert proj['sources']['mail']['status']=='unavailable'


def test_state_history_survives_unknown_transitions_and_isolates_agent_id_changes():
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    hex_str='4ae7652e8db94382888ba2b966981be8'
    clock=[100.0]
    data=inputs()
    data['agents']={
        'scope_mode':'instance',
        'mail_instance_id':uuid_str,
        'agents':[
            {'name':'Alpha','running':True,'state':'run','act_state':'work','last_active':100,
             'mail_instance_id':uuid_str,'mail_agent_id':7},
            {'name':'Helper','running':True,'state':'run','act_state':'','last_active':100,
             'mail_instance_id':uuid_str,'mail_agent_id':None},
        ],
    }
    data['graph']={'nodes':[],'spawn':[]}
    store=SnapshotStore(lambda key:data[key],clock=lambda:clock[0])
    store.snapshot('day')

    clock[0]+=11
    data['agents']['agents'][0]['act_state']='wait'
    wait_snap=store.snapshot('day')
    assert [(s['from'],s['to'],s.get('mail_agent_id')) for s in wait_snap['timeline']['states']]==[('work','wait',7)]

    # Two consecutive unknown observations with Helper still running must keep Alpha's history.
    for _ in range(2):
        clock[0]+=11
        data['agents']['agents'][0].update(running=None,state='unknown',act_state='')
        unknown_snap=store.snapshot('day')
        assert [(s['from'],s['to'],s.get('mail_agent_id')) for s in unknown_snap['timeline']['states']]==[('work','wait',7)]

    # Replacing Alpha with a new mail_agent_id under the same instance must not leak ID 7's history.
    clock[0]+=11
    data['agents']['agents'][0].update(running=True,state='run',act_state='work',mail_agent_id=8)
    replaced=store.snapshot('day')
    assert replaced['timeline']['states']==[]
    clock[0]+=11
    data['agents']['agents'][0]['act_state']='wait'
    replaced_wait=store.snapshot('day')
    assert [(s['mail_instance_id'],s['mail_agent_id'],s['from'],s['to']) for s in replaced_wait['timeline']['states']]==[
        (hex_str,8,'work','wait')
    ]


def test_row_scoped_fresh_snapshot_scans_past_leading_null_mail_agent_id():
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    hex_str='4ae7652e8db94382888ba2b966981be8'
    data=inputs()
    data['agents']={
        'agents':[
            {'name':'HelperSession','running':True,'state':'run','last_active':95,
             'mail_instance_id':uuid_str,'mail_agent_id':None},
            {'name':'Alpha','running':True,'state':'run','act_state':'work','last_active':96,
             'mail_instance_id':uuid_str,'mail_agent_id':7},
        ],
    }
    edge={'source':'Alpha','target':'Alpha','kind':'to','count':1,'last_ts':96,
          'mail_instance_id':uuid_str,'source_agent_id':7,'target_agent_id':7}
    data['graph']={'mail_instance_id':uuid_str,'nodes':[data['agents']['agents'][1]],'spawn':[edge]}
    data['mail:day']={**data['mail:day'],'mail_instance_id':uuid_str,'edges':[edge],'events':[]}
    store=SnapshotStore(lambda key:data[key],clock=lambda:100.0)
    snap=store.snapshot('day')
    by_name={a['name']:a for a in snap['agents']}
    assert set(by_name)=={'HelperSession','Alpha'}
    assert 'mail_instance_id' not in by_name['HelperSession']
    assert by_name['Alpha']['mail_instance_id']==hex_str and by_name['Alpha']['mail_agent_id']==7
    assert snap['sources']['graph']['status']=='available' and snap['sources']['mail']['status']=='available'
    assert len(snap['graph']['edges'])==1 and len(snap['graph']['spawn'])==1


def test_projection_skips_peer_mail_shadow_rows_while_preserving_local_edges():
    data = inputs()
    alpha = {**data['agents']['agents'][0], 'name': 'Alpha', 'last_active': 96}
    beta = {**alpha, 'name': 'Beta', 'last_active': 95}
    gamma = {**alpha, 'name': 'Gamma', 'last_active': 94}
    shadow = {'name': 'RemoteOne@host-b', 'program': 'peer-mail', 'running': False, 'last_active': 96}
    shadow_plain = {'name': 'ShadowRelay', 'program': 'peer-mail', 'running': False, 'last_active': 96}
    data['agents'] = {'agents': [alpha, beta, gamma]}
    data['graph'] = {
        'nodes': [alpha, beta, gamma, shadow, shadow_plain],
        'spawn': [
            {'source': 'Alpha', 'target': 'Beta'},
            {'source': 'RemoteOne@host-b', 'target': 'Alpha'},
        ],
    }
    data['mail:day'] = {
        **data['mail:day'],
        'edges': [
            {'source': 'Alpha', 'target': 'Beta', 'kind': 'to', 'count': 2, 'last_ts': 95},
            {'source': 'Alpha', 'target': 'Gamma', 'kind': 'to', 'count': 1, 'last_ts': 94},
            {'source': 'RemoteOne@host-b', 'target': 'Alpha', 'kind': 'to', 'count': 3, 'last_ts': 96},
        ],
        'events': [
            {'key': 'a' * 32, 'source': 'Alpha', 'target': 'Beta', 'kind': 'to', 'count': 1, 'event_at': 95},
            {'key': 'b' * 32, 'source': 'RemoteOne@host-b', 'target': 'Alpha', 'kind': 'to', 'count': 1, 'event_at': 96},
        ],
    }
    store = SnapshotStore(lambda key: data[key], clock=lambda: 100.0)
    snap = store.snapshot('day')
    assert snap['sources']['graph']['status'] == 'available'
    assert snap['sources']['mail']['status'] == 'available'
    assert [a['name'] for a in snap['agents']] == ['Alpha', 'Beta', 'Gamma']
    assert {(e['source'], e['target']) for e in snap['graph']['edges']} == {('Alpha', 'Beta'), ('Alpha', 'Gamma')}
    assert [(e['source'], e['target']) for e in snap['graph']['spawn']] == [('Alpha', 'Beta')]
    assert [(e['source'], e['target']) for e in snap['timeline']['mail']] == [('Alpha', 'Beta')]

    # Malformed non-shadow names must still be rejected by NAME validation.
    with pytest.raises(ValueError, match='invalid_public_name'):
        project_graph({'nodes': [{'name': '<img-onerror>'}], 'spawn': []})
    with pytest.raises(ValueError, match='invalid_public_name'):
        project_mail({**data['mail:all'], 'edges': [{'source': '<img-onerror>@host-b', 'target': 'Alpha', 'kind': 'to', 'count': 1, 'last_ts': 90}]}, 'all')


def test_codex_catalog_resolved_once_per_snapshot(monkeypatch):
    import dashboard.mobile_projection as mp

    calls = [0]
    if mp._CODEX_MODELS is None:
        pytest.skip('codex_models unavailable')

    orig = mp._CODEX_MODELS.resolve_catalog

    def counting_resolve(*args, **kwargs):
        calls[0] += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(mp._CODEX_MODELS, 'resolve_catalog', counting_resolve)
    inst = 'a' * 32
    agents = [
        {'name': f'Codex{i}', 'program': 'codex', 'harness_kind': 'codex', 'provider': 'openai',
         'model': 'gpt-5.4', 'effort': 'high', 'running': True, 'state': 'run', 'act_state': 'work',
         'last_active': 100.0, 'mail_instance_id': inst, 'mail_agent_id': i}
        for i in range(1, 21)
    ]
    data = {
        'agents': {'scope_mode': 'instance', 'mail_instance_id': inst, 'agents': agents},
        'graph': {'scope_mode': 'instance', 'mail_instance_id': inst, 'nodes': agents, 'spawn': [], 'degraded': False},
        'mail:day': {'status': 'available', 'window': 'day', 'scope_mode': 'instance', 'mail_instance_id': inst,
                     'scope': 'b' * 32, 'next_cursor': None, 'edges': [], 'events': [],
                     'events_truncated': False, 'edges_truncated': False, 'degraded': False},
    }
    store = SnapshotStore(lambda key: data[key], clock=lambda: 100.0)
    snap = store.snapshot('day')
    assert len(snap['agents']) == 20
    assert calls[0] == 1


def test_swr_snapshot_returns_previous_immediately_on_every_reopen():
    import threading
    import time

    inst = 'a' * 32
    clock = [100.0]
    calls = []
    started = threading.Event()
    release = threading.Event()
    live_row = {'name': 'LiveOne', 'provider': 'anthropic', 'running': True, 'state': 'run',
                'act_state': 'work', 'last_active': 100.0, 'mail_instance_id': inst, 'mail_agent_id': 1}
    extra_row = {'name': 'NewTwo', 'provider': 'openai', 'running': True, 'state': 'run',
                 'act_state': 'wait', 'last_active': 120.0, 'mail_instance_id': inst, 'mail_agent_id': 2}

    def fetch(key):
        calls.append(key)
        if key == 'agents' and len([c for c in calls if c == 'agents']) >= 2:
            started.set()
            release.wait(5.0)
            return {'scope_mode': 'instance', 'mail_instance_id': inst, 'agents': [live_row, extra_row]}
        if key == 'agents':
            return {'scope_mode': 'instance', 'mail_instance_id': inst, 'agents': [live_row]}
        if key == 'graph':
            return {'scope_mode': 'instance', 'mail_instance_id': inst, 'nodes': [live_row],
                    'spawn': [], 'degraded': False}
        if key == 'mail:day':
            return {'status': 'available', 'window': 'day', 'scope_mode': 'instance', 'mail_instance_id': inst,
                    'scope': 'b' * 32, 'next_cursor': None, 'edges': [], 'events': [],
                    'events_truncated': False, 'edges_truncated': False, 'degraded': False}
        raise ValueError(key)

    store = SnapshotStore(fetch, clock=lambda: clock[0], refresh_seconds=10, stale_while_revalidate=True)
    # Cold start populates the first full snapshot synchronously.
    first = store.snapshot('day')
    assert not first.get('refreshing')
    assert [a['name'] for a in first['agents']] == ['LiveOne']

    # Reopen >30s later: must return immediately with refreshing=True and status='stale'!
    clock[0] = 140.0
    t0 = time.monotonic()
    stale = store.snapshot('day')
    assert time.monotonic() - t0 < 0.2
    assert stale.get('refreshing') is True
    assert stale['sources']['agents']['status'] == 'stale'
    assert stale['sources']['agents']['age_seconds'] == 40
    assert [a['name'] for a in stale['agents']] == ['LiveOne']

    # Concurrent reopen while background refresh is in flight also returns immediately.
    assert started.wait(3.0)
    concurrent = store.snapshot('day')
    assert concurrent.get('refreshing') is True
    assert len([c for c in calls if c == 'agents']) == 2

    # Once background refresh finishes, full updated snapshot is served cleanly.
    release.set()
    deadline = time.monotonic() + 5.0
    updated = concurrent
    while time.monotonic() < deadline:
        updated = store.snapshot('day')
        if not updated.get('refreshing'):
            break
        time.sleep(0.02)
    assert not updated.get('refreshing')
    assert {a['name'] for a in updated['agents']} == {'LiveOne', 'NewTwo'}
    assert updated['sources']['agents']['status'] == 'available'

    # Reopen MUCH later (e.g. 5 hours): SWR STILL returns immediately!
    clock[0] = 140.0 + 18000.0
    t0 = time.monotonic()
    later = store.snapshot('day')
    assert time.monotonic() - t0 < 0.2
    assert later.get('refreshing') is True
    assert later['sources']['agents']['status'] == 'stale'


def test_swr_second_poll_stays_refreshing_while_only_agents_is_still_inflight():
    import threading

    inst = 'a' * 32
    clock = [100.0]
    agents_calls = [0]
    agents_started = threading.Event()
    agents_release = threading.Event()
    graph_done = threading.Event()
    mail_done = threading.Event()
    row = {'name': 'Alpha', 'provider': 'anthropic', 'running': True, 'state': 'run',
           'act_state': 'work', 'last_active': 100.0, 'mail_instance_id': inst, 'mail_agent_id': 1}

    def fetch(key):
        if key == 'agents':
            agents_calls[0] += 1
            if agents_calls[0] == 2:
                agents_started.set()
                agents_release.wait(5.0)
            return {'scope_mode': 'instance', 'mail_instance_id': inst, 'agents': [row]}
        if key == 'graph':
            graph_done.set()
            return {'scope_mode': 'instance', 'mail_instance_id': inst, 'nodes': [row], 'spawn': [], 'degraded': False}
        if key == 'mail:day':
            mail_done.set()
            return {'status': 'available', 'window': 'day', 'scope_mode': 'instance', 'mail_instance_id': inst,
                    'scope': 'b' * 32, 'next_cursor': None, 'edges': [], 'events': [],
                    'events_truncated': False, 'edges_truncated': False, 'degraded': False}
        raise ValueError(key)

    store = SnapshotStore(fetch, clock=lambda: clock[0], refresh_seconds=10, stale_while_revalidate=True)
    assert not store.snapshot('day').get('refreshing')

    # Advance past refresh_seconds: graph & mail finish immediately while agents hangs.
    clock[0] = 115.0
    graph_done.clear()
    mail_done.clear()
    first_swr = store.snapshot('day')
    assert first_swr.get('refreshing') is True
    assert agents_started.wait(3.0)
    assert graph_done.wait(3.0) and mail_done.wait(3.0)

    try:
        # Now due is False for graph, mail, AND agents (attempted=115.0), yet agents is STILL in flight.
        # A 2nd poll MUST still report refreshing=True instead of pretending the old roster is fresh.
        second_swr = store.snapshot('day')
        assert second_swr.get('refreshing') is True
    finally:
        agents_release.set()


def test_initial_failed_agents_retries_on_next_poll():
    attempts = [0]
    inst = 'a' * 32
    row = {'name': 'Alpha', 'provider': 'anthropic', 'running': True, 'state': 'run',
           'act_state': 'work', 'last_active': 100.0, 'mail_instance_id': inst, 'mail_agent_id': 1}

    def fetch(key):
        if key == 'agents':
            attempts[0] += 1
            if attempts[0] == 1:
                raise OSError('transient_503')
            return {'scope_mode': 'instance', 'mail_instance_id': inst, 'agents': [row]}
        if key == 'graph':
            return {'scope_mode': 'instance', 'mail_instance_id': inst, 'nodes': [row], 'spawn': [], 'degraded': False}
        if key == 'mail:day':
            return {'status': 'available', 'window': 'day', 'scope_mode': 'instance', 'mail_instance_id': inst,
                    'scope': 'b' * 32, 'next_cursor': None, 'edges': [], 'events': [],
                    'events_truncated': False, 'edges_truncated': False, 'degraded': False}
        raise ValueError(key)

    store = SnapshotStore(fetch, clock=lambda: 100.0, refresh_seconds=10)
    first = store.snapshot('day')
    assert first['sources']['agents']['status'] == 'unavailable'
    second = store.snapshot('day')
    assert second['sources']['agents']['status'] == 'available'
    assert attempts[0] == 2
