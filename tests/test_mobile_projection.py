import copy
import pytest
from dashboard.mobile_projection import SnapshotStore, project_agents, project_graph, project_mail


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
    with pytest.raises(ValueError):project_agents({'agents':[duplicate]})


def test_actual_fresh_instance_roster_projection_preserves_identity_bytes(tmp_path):
    import asyncio
    from uuid import UUID,uuid4
    from agentstack_mail.fresh_runtime import FreshRuntime
    async def run():
        runtime=await FreshRuntime.initialize(tmp_path/'fresh-instance')
        try:
            registered=await runtime.register_local(request_id=str(uuid4()),name='ProjectionAgent',
                program='claude-code',model='fixture-model')
            instance=runtime.config['instance_id']
            assert UUID(instance).hex==instance and len(instance)==32
            row=dict(name=registered['name'],program='claude-code',model='fixture-model',
                mail_instance_id=instance,mail_agent_id=registered['agent_id'],state='unknown',running=None,retired=False)
            result=project_agents({'mail_instance_id':instance,'agents':[row]})[0]
            assert result['mail_instance_id']==instance and result['mail_agent_id']==registered['agent_id']
            for invalid in (str(UUID(instance)),'A'+instance[1:],'g'*32,'x',instance+'0'):
                with pytest.raises(ValueError):project_agents({'agents':[{**row,'mail_instance_id':invalid}]})
        finally:await runtime.close()
    asyncio.run(run())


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
    import threading
    started,release=threading.Event(),threading.Event();data=inputs();calls=[]
    def fetch(key):
        calls.append(key)
        if key=='agents':started.set();assert release.wait(2)
        return data[key]
    store=SnapshotStore(fetch);worker=threading.Thread(target=store.snapshot)
    worker.start()
    try:
        assert started.wait(2)
        pending=store.snapshot()
        assert pending['refreshing'] and pending['sources']['agents']['status']=='unavailable'
        assert calls==['agents']
    finally:
        release.set();worker.join(3)
    assert not worker.is_alive() and len(calls)==3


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
    ('antigravity', 'gemini-3-pro', 'high', 5, 2),
    ('dsh', 'deepseek-v4', 'high', 5, 2),
    ('hermes', 'hermes-4-70b', 'high', 5, 2),
])
def test_scrubber_stops_come_from_the_model_ladder(harness, model, effort, count, index):
    """The thumb sits on the same ladder the header's pips are drawn from."""
    from dashboard.mobile_projection import project_agent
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
