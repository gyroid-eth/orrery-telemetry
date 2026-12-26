"""Offline publication + real encrypted payloads; never contacts a push service."""
import base64
import copy
import http.client
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from dashboard import mobile_push as push, mobile_relay as relay
from test_mobile_relay import serving


def b64(value):return base64.urlsafe_b64encode(value).decode().rstrip('=')


def recipient(suffix='a'):
    key=ec.generate_private_key(ec.SECP256R1())
    return key,{'endpoint':'https://fcm.googleapis.com/fcm/send/'+suffix*40,'keys':{
        'auth':b64(b'a'*16),'p256dh':b64(key.public_key().public_bytes(serialization.Encoding.X962,serialization.PublicFormat.UncompressedPoint))}}


@pytest.fixture
def env(tmp_path):
    agent=dict(name='SampleAgent',mail_instance_id='a'*32,mail_agent_id=1,running=True,act_state='wait',retired=False)
    state=dict(agents=[agent],events=[dict(id='old',kind='text',role='assistant',text='Previous result.')],demo=False,calls=[],now=100)
    def roster():return state['agents']
    def history(name):return {'events':state['events']}
    def sender(sub,payload,*_):state['calls'].append((sub,copy.deepcopy(payload)));return state.get('code',201)
    service=push.PushService(tmp_path/'push','owner@example.test','https://phone.example.ts.net:9443',
        roster,history,lambda:{'on':state['demo'],'supported':state.get('demo_supported',True)},enabled=True,sender=sender,ready=lambda:True,clock=lambda:state['now'])
    service.public_key()
    _,sub=recipient()
    def save(**changes):
        return service.call('save',{'subscription':sub,'agent':'SampleAgent','reply_needed':True,'finished':True,'previews':False,**changes})
    save()
    def tick(act=None,count=1):
        if act is not None:agent['act_state']=act
        for _ in range(count):state['now']+=5;service.tick()
    return SimpleNamespace(service=service,state=state,agent=agent,sub=sub,save=save,tick=tick)


def test_opt_out_has_no_optional_import_directory_or_thread(tmp_path,monkeypatch):
    monkeypatch.setattr(push,'dependency_ready',lambda:pytest.fail('dependency touched'))
    service=push.PushService(tmp_path/'absent','o','https://example.test',None,None,None)
    service.start();assert not service.capability()['available']
    assert not (tmp_path/'absent').exists() and service.thread is None


def test_save_status_remove_preserves_key_and_private_modes(env):
    service=env.service
    assert service.call('status',{'subscription':env.sub,'agent':'SampleAgent'})==dict(enabled=True,reply_needed=True,finished=True,previews=False)
    old=(service.root/'vapid.pem').read_bytes()
    assert service.public_key()==service.public_key()
    for path in [service.root/'vapid.pem',service.root/'subscriptions.json']:
        assert path.stat().st_mode&0o777==0o600
    assert service.root.stat().st_mode&0o777==0o700
    env.save(finished=False,previews=True)
    service.call('remove',{'subscription':env.sub})
    assert not service.devices and (service.root/'vapid.pem').read_bytes()==old
    assert not service.call('status',{'subscription':env.sub,'agent':'SampleAgent'})['enabled']


def test_lost_key_is_not_regenerated_for_existing_subscriptions(env):
    (env.service.root/'vapid.pem').unlink()
    with pytest.raises(push.PushError,match='key_unavailable'):env.service.public_key()
    loaded=push.PushService(env.service.root,env.service.owner,env.service.origin,None,None,None,enabled=True,ready=lambda:True)
    assert not loaded.capability()['available'] and not (env.service.root/'vapid.pem').exists()


@pytest.mark.parametrize('damage',['owner','mode','symlink','invalid_json','bad_device'])
def test_unsafe_persistence_is_fail_closed(env,damage,tmp_path):
    service=env.service;path=service.root/'subscriptions.json'
    if damage=='owner':
        value=json.loads(path.read_text());value['owner']='wrong';path.write_text(json.dumps(value))
    elif damage=='mode':path.chmod(0o644)
    elif damage=='symlink':
        old=path.read_bytes();path.unlink();other=tmp_path/'other';other.write_bytes(old);path.symlink_to(other)
    elif damage=='invalid_json':path.write_text('{')
    else:path.write_text(json.dumps({'owner':push.digest([service.owner,service.origin]),'devices':{'x':{}},'sent':[]}))
    loaded=push.PushService(service.root,service.owner,service.origin,None,None,None,enabled=True,ready=lambda:True)
    assert not loaded.capability()['available'] and not loaded.devices


@pytest.mark.parametrize('act',['ask','question','work','wait'])
def test_initial_snapshot_never_notifies(env,act):
    env.tick(act,5);assert env.state['calls']==[]


@pytest.mark.parametrize('scenario',['turn_on_mid_task','relay_restart','gap_40s'])
def test_first_seen_working_agent_notifies_on_completion(env,scenario):
    if scenario=='turn_on_mid_task':
        env.service.call('remove',{'subscription':env.sub})
        env.tick('work',2)
        env.save(finished=True,previews=False)
        env.tick('work',2)
    elif scenario=='relay_restart':
        env.tick();env.tick('work',2)
        restarted=push.PushService(
            env.service.root,env.service.owner,env.service.origin,
            env.service.roster,env.service.history,env.service.demo,
            enabled=True,sender=env.service.sender,ready=lambda:True,clock=env.service.clock)
        env.service=restarted
        for _ in range(2):env.state['now']+=5;restarted.tick()
    else:
        env.tick();env.tick('work',2)
        env.state['now']+=40;env.service.tick()
        env.tick('work',2)
    env.state['events'].append(dict(id='new',kind='text',role='assistant',text='Done.'))
    env.agent['act_state']='wait'
    for _ in range(3):env.state['now']+=5;env.service.tick()
    assert [p['title'] for _,p in env.state['calls']]==['SampleAgent — Work finished']


def test_first_seen_working_agent_without_new_reply_does_not_notify(env):
    env.tick('work',2)
    env.tick('wait',3)
    assert env.state['calls']==[]


@pytest.mark.parametrize('act',['ask','question'])
def test_all_agent_reply_needed_debounced_and_once(env,act):
    env.save(finished=False);env.tick();env.tick(act)
    assert not env.state['calls']
    env.tick(count=8)
    assert len(env.state['calls'])==1
    body=env.state['calls'][0][1]
    assert body['title']=='SampleAgent — Reply needed'
    assert body['body']==('Question' if act=='question' else 'Approval requested')


def test_work_end_needs_new_assistant_response_and_no_user_after_it(env):
    env.tick();env.tick('work')
    env.state['events'].append(dict(id='new',role='assistant',kind='text',text='The checks passed.'))
    env.tick('wait',2)
    assert len(env.state['calls'])==1 and env.state['calls'][0][1]['title'].endswith('Work finished')
    assert env.state['calls'][0][1]['body']==''
    env.tick('work');env.tick('wait',2)
    assert len(env.state['calls'])==1
    env.tick('work');env.state['events'] += [dict(id='next',role='assistant',kind='text',text='Next result.'),dict(id='user',role='user',kind='text',text='Continue.')]
    env.tick('wait',2);assert len(env.state['calls'])==1


@pytest.mark.parametrize('end',['ask','question','unknown','finished','gone'])
def test_approval_disconnect_unknown_and_exit_are_not_work_completion(env,end):
    env.save(reply_needed=False);env.tick();env.tick('work')
    env.state['events'].append(dict(id='new',role='assistant',kind='text',text='A reply.'))
    env.tick(end,3);assert not env.state['calls']


def test_opted_out_agent_and_phone_are_not_sent_completion(env):
    env.save(finished=False,reply_needed=False);env.tick();env.tick('work')
    env.state['events'].append(dict(id='new',role='assistant',kind='text',text='Done.'))
    env.tick('wait',3);assert not env.state['calls']


def test_preview_opt_in_and_sensitive_filter(env):
    env.save(previews=True);env.tick();env.tick('work')
    env.state['events'].append(dict(id='new',role='assistant',kind='text',text='The checks passed.'))
    env.tick('wait',2);assert env.state['calls'][-1][1]['body']=='The checks passed.'
    env.tick('work');env.state['events'].append(dict(id='secret',role='assistant',kind='text',text='token: sensitive-value'))
    env.tick('wait',2);assert env.state['calls'][-1][1]['body']==''


@pytest.mark.parametrize('text',['password=abc','API_KEY abc','/Users/example/private.txt','C:\\Users\\private.txt','![image](file.png)','```command```','Bearer aaa','a'*40,'<secret>','to\u200bken: sensitive'])
def test_private_text_never_enters_preview(text):assert push.preview(text)==''


def test_plain_preview_is_bounded():assert len(push.preview('Result is ready. '*100))==600


@pytest.mark.parametrize('reason',['sleep','generation','missing_agent'])
def test_resume_generation_and_lost_roster_reset_baseline(env,reason):
    env.tick();env.tick('work');env.state['events'].append(dict(id='new',role='assistant',kind='text',text='Done.'))
    if reason=='sleep':env.state['now']+=60
    elif reason=='generation':env.agent['_generation']=42
    else:env.state['agents']=[];env.tick();env.state['agents']=[env.agent]
    env.tick('wait',3);assert not env.state['calls']


def test_retry_is_bounded_and_expired_subscription_removed(env):
    env.state['code']=503;env.tick();env.tick('ask',2);env.tick(count=20)
    assert len(env.state['calls'])==3 and not env.service.pending
    env.state['code']=410;env.tick('wait');env.tick('ask',2)
    assert not env.service.devices


def test_device_and_queue_limits(env):
    for n in range(1,push.MAX_DEVICES):
        _,sub=recipient(str(n));env.service.call('save',dict(subscription=sub,agent='SampleAgent',reply_needed=True,finished=False,previews=False))
    _,sub=recipient('z')
    with pytest.raises(push.PushError,match='device_limit'):env.service.call('save',dict(subscription=sub,agent='SampleAgent',reply_needed=True,finished=False,previews=False))
    env.tick();env.tick('ask',2)
    assert len(env.state['calls'])==4 and len(env.service.pending)==4


@pytest.mark.parametrize('url',['http://fcm.googleapis.com/fcm/send/'+'a'*40,'https://fcm.googleapis.com.evil.test/fcm/send/'+'a'*40,'https://127.0.0.1/x','https://fcm.googleapis.com:444/fcm/send/'+'a'*40,'https://fcm.googleapis.com/fcm/send/'+'a'*40+'?q=x','https://user@fcm.googleapis.com/fcm/send/'+'a'*40])
def test_endpoint_cannot_choose_host_port_scheme_query_or_user(url):
    _,sub=recipient();sub['endpoint']=url
    with pytest.raises(push.PushError):push.subscription(sub)


@pytest.mark.parametrize('addresses',[['127.0.0.1'],['10.0.0.1'],['169.254.169.254'],['::1'],['224.0.0.1'],['8.8.8.8','192.168.1.1']])
def test_even_allowed_provider_dns_must_resolve_only_public(monkeypatch,addresses):
    monkeypatch.setattr(push.socket,'getaddrinfo',lambda *_args,**_kw:[(2,1,6,'',(a,443)) for a in addresses])
    monkeypatch.setattr(push.socket,'create_connection',lambda *_args,**_kw:pytest.fail('socket opened'))
    with pytest.raises(push.PushError):push.SafeTransport().post(recipient()[1]['endpoint'],headers={},data=b'')


def test_public_ip_is_pinned_tls_uses_provider_name_and_redirect_is_not_followed(monkeypatch):
    calls=[]
    monkeypatch.setenv('HTTPS_PROXY','https://evil.test')
    monkeypatch.setattr(push.socket,'getaddrinfo',lambda *_a,**_k:[(2,1,6,'',('8.8.8.8',443))])
    monkeypatch.setattr(push.socket,'create_connection',lambda address,**kw:calls.append(address) or SimpleNamespace(close=lambda:None))
    monkeypatch.setattr(push.ssl,'create_default_context',lambda:SimpleNamespace(wrap_socket=lambda raw,server_hostname:calls.append(server_hostname) or raw))
    monkeypatch.setattr(push.http.client.HTTPSConnection,'request',lambda self,*a,**k:self.connect())
    monkeypatch.setattr(push.http.client.HTTPSConnection,'getresponse',lambda self:SimpleNamespace(status=302,read=lambda n:b''))
    code=push.SafeTransport().post(recipient()[1]['endpoint'],headers={},data=b'').status_code
    assert code==302 and calls==[('8.8.8.8',443),'fcm.googleapis.com']


def test_real_encryption_and_vapid_with_no_network(env,monkeypatch):
    http_ece=pytest.importorskip('http_ece')
    pytest.importorskip('pywebpush')
    receiver,sub=recipient();captured={}
    def post(self,url,**kwargs):captured.update(kwargs);return SimpleNamespace(status_code=201,text='',headers={})
    monkeypatch.setattr(push.SafeTransport,'post',post)
    payload=dict(title='Fixture',body='A result.',agent='SampleAgent',tag='a'*32)
    assert push.publish(sub,payload,env.service.root/'vapid.pem','mailto:'+env.service.owner)==201
    assert b'A result.' not in captured['data']
    decrypted=http_ece.decrypt(captured['data'],private_key=receiver,auth_secret=b'a'*16,version='aes128gcm')
    assert json.loads(decrypted)==payload
    assert any(k.lower()=='authorization' and v.startswith('vapid ') for k,v in captured['headers'].items())
    assert {k.lower():v for k,v in captured['headers'].items()}['urgency']=='high'


@pytest.mark.parametrize('case',['ok','wrong_owner','wrong_origin','no_origin','oversize','duplicate'])
def test_real_http_subscription_boundary(env,case):
    env.service.call('remove',{'subscription':env.sub})
    config=relay.Config(env.service.owner,env.service.origin)
    server=relay.make_server(config,push_service=env.service,test_port=0)
    headers={'Host':'phone.example.ts.net:9443','Tailscale-User-Login':env.service.owner,'Origin':env.service.origin,'Content-Type':'application/json'}
    if case=='wrong_owner':headers['Tailscale-User-Login']='other@example.test'
    if case=='wrong_origin':headers['Origin']='https://other.test'
    if case=='no_origin':headers.pop('Origin')
    data=json.dumps(dict(subscription=env.sub,agent='SampleAgent',reply_needed=True,finished=True,previews=False)).encode()
    if case=='oversize':data=b'x'*16385
    if case=='duplicate':data=b'{"a":1,"a":2}'
    with serving(server) as port:
        con=http.client.HTTPConnection('127.0.0.1',port,timeout=4)
        try:
            con.request('POST','/view/push/save',body=data,headers=headers);response=con.getresponse();response.read()
            assert response.status==(200 if case=='ok' else 400 if case=='duplicate' else 403)
            assert bool(env.service.devices)==(case=='ok')
        finally:con.close()


def test_legacy_roster_choices_use_reserved_name_and_reset_on_session_recreation():
    raw=dict(agents=[dict(name='LegacyAgent',project_key='/workspace/one',running=True,act_state='wait',created=1)])
    first=push.project_roster(raw)[0];raw['agents'][0]['created']=2;second=push.project_roster(raw)[0]
    assert push.identity(first)==push.identity(second) and first['_generation']!=second['_generation']
    raw['agents'][0]['project_key']='/workspace/two'
    assert push.identity(first)!=push.identity(push.project_roster(raw)[0])


def test_record_lag_can_settle_within_the_bounded_completion_window(env):
    env.tick();env.tick('work',30);env.tick('wait',3)
    assert not env.state['calls']
    env.state['events'].append(dict(id='late',role='assistant',kind='text',text='A delayed result.'))
    env.tick();assert len(env.state['calls'])==1


def test_same_reply_wait_after_a_state_glitch_is_not_sent_twice(env):
    env.tick();env.tick('work');env.tick('question',2)
    env.tick('wait',2);env.tick('question',2)
    assert len(env.state['calls'])==1
    env.tick('work');env.tick('question',2)
    assert len(env.state['calls'])==2


def test_queue_flood_is_coalesced_and_bounded(env):
    env.state['agents']=[dict(env.agent,name='Agent'+str(n),mail_agent_id=n+1) for n in range(80)]
    env.tick()
    for agent in env.state['agents']:agent['act_state']='ask'
    env.tick(count=2)
    assert len(env.service.pending)<=push.MAX_PENDING and len(env.state['calls'])==4


def test_slow_publication_does_not_block_phone_unsubscribe(env):
    entered=threading.Event();release=threading.Event();removed=threading.Event()
    def slow(*_):entered.set();release.wait(3);return 201
    env.service.sender=slow;env.tick();env.tick('ask')
    worker=threading.Thread(target=env.tick)
    remove=threading.Thread(target=lambda:(env.service.call('remove',{'subscription':env.sub}),removed.set()))
    worker.start()
    try:
        assert entered.wait(2);remove.start();assert removed.wait(1)
    finally:
        release.set();worker.join(4)
        if remove.ident:remove.join(4)
    assert not worker.is_alive() and not remove.is_alive() and not env.service.devices


def test_observer_runs_with_no_browser_and_closes_its_thread(env,monkeypatch):
    monkeypatch.setattr(push,'INTERVAL',.01)
    env.service.start()
    try:
        deadline=time.monotonic()+2
        while not env.service.previous and time.monotonic()<deadline:time.sleep(.01)
        assert env.service.previous
        env.agent['act_state']='ask'
        while not env.state['calls'] and time.monotonic()<deadline:time.sleep(.01)
        assert len(env.state['calls'])==1
    finally:env.service.close()
    assert not env.service.thread.is_alive()


@pytest.mark.parametrize('agents_count',[9,25])
def test_simultaneous_work_baselines_carry_over_without_losing_completions(env,agents_count):
    # Review proof: the ninth selected agent used to lose its whole turn.
    agents=[dict(env.agent,name='Agent'+str(n),mail_agent_id=n+1) for n in range(agents_count)]
    env.state['agents']=agents
    for agent in agents:
        env.service.call('save',dict(subscription=env.sub,agent=agent['name'],reply_needed=False,finished=True,previews=False))
    reads=[]
    env.service.history=lambda name:reads.append(name) or {'events':env.state['events']}
    env.tick()
    for agent in agents:agent['act_state']='work'
    for _ in range((agents_count+7)//8):
        before=len(reads);env.tick();assert len(reads)-before<=8
    assert len(reads)==agents_count and set(reads)=={a['name'] for a in agents}
    assert all(env.service.previous[push.identity(a)]['baseline']=='old' for a in agents)
    env.state['events'].append(dict(id='new',kind='text',role='assistant',text='Done.'))
    for agent in agents:agent['act_state']='wait'
    env.tick(count=agents_count//4+3)
    titles=[p['title'] for _,p in env.state['calls']]
    assert set(titles)=={a['name']+' — Work finished' for a in agents} and len(titles)==agents_count


def test_unavailable_baselines_do_not_starve_unattempted_or_new_baselines(env):
    agents=[dict(env.agent,name='Agent'+str(n),mail_agent_id=n+1) for n in range(17)]
    env.state['agents']=agents
    for agent in agents:
        env.service.call('save',dict(subscription=env.sub,agent=agent['name'],reply_needed=True,finished=True,previews=True))
    reads=[]
    def history(name):
        reads.append(name)
        if int(name[5:])<8:return {'events':None}
        return {'events':env.state['events']}
    env.service.history=history;env.tick()
    for agent in agents[:16]:agent['act_state']='work'
    env.tick();assert reads==['Agent'+str(n) for n in range(8)]
    agents[16]['act_state']='work';env.tick()
    assert reads[8:]==['Agent'+str(n) for n in range(8,16)]
    env.tick(count=2)
    assert env.service.previous[push.identity(agents[16])]['baseline']=='old'
    assert all(env.service.previous[push.identity(a)]['baseline_pending'] for a in agents[:8])


@pytest.mark.parametrize('adapter',['history','roster','demo'])
@pytest.mark.parametrize('gap',[300,-300])
def test_sleep_inside_observation_discards_it_and_next_tick_only_baselines(env,adapter,gap):
    env.tick();env.tick('work')
    env.state['events'].append(dict(id='new',kind='text',role='assistant',text='Done.'))
    env.tick('wait')
    original=getattr(env.service,adapter)
    def interrupted(*args):
        result=original(*args);env.state['now']+=gap;return result
    setattr(env.service,adapter,interrupted)
    env.tick()
    assert not env.state['calls'] and not env.service.pending and not env.service.previous
    setattr(env.service,adapter,original)
    env.tick(count=3);assert not env.state['calls']
    env.tick('work');env.state['events'].append(dict(id='later',kind='text',role='assistant',text='A fresh result.'))
    env.tick('wait',2);assert len(env.state['calls'])==1


def test_sleep_during_first_send_discards_remaining_phones(env):
    for suffix in ['b','c','d']:
        _,sub=recipient(suffix)
        env.service.call('save',dict(subscription=sub,agent='SampleAgent',reply_needed=True,finished=False,previews=False))
    calls=[]
    def sender(sub,payload,*_):
        calls.append(copy.deepcopy(payload));env.state['now']+=300;return 201
    env.service.sender=sender;env.tick();env.tick('ask',2)
    # The in-flight first publication cannot be recalled, but the other three
    # must not be sent after waking. Its successful dedup marker is retained.
    assert len(calls)==len(env.service.sent)==1
    assert not env.service.pending and not env.service.previous
    env.tick(count=3);assert len(calls)==1


def test_sleep_inside_presend_demo_check_sends_nothing(env):
    env.tick();env.tick('ask')
    checks=0
    def demo():
        nonlocal checks
        checks+=1
        env.state['now']+=300
        return {'supported':True,'on':False}
    env.service.demo=demo;env.tick()
    assert checks==1 and not env.state['calls'] and not env.service.previous and not env.service.pending


def test_pending_expiry_uses_each_sends_current_time(env):
    # Keep the current roster fresh while a prior retry reaches its own TTL.
    env.state['code']=503;env.tick();env.tick('ask',2)
    for event in env.service.pending.values():
        event['created']=env.state['now']-113;event['due']=env.state['now']
    def demo():env.state['now']+=3;return {'supported':True,'on':False}
    env.service.demo=demo;env.tick()
    assert len(env.state['calls'])==1 and not env.service.pending


def test_payload_uses_latest_preview_preference_at_publication(env):
    env.save(previews=True);env.state['code']=503;env.tick();env.tick('work')
    env.state['events'].append(dict(id='new',kind='text',role='assistant',text='The checks passed.'))
    env.tick('wait',2);assert env.state['calls'][-1][1]['body']=='The checks passed.'
    env.save(previews=False);env.state['code']=201;env.tick(count=3)
    assert env.state['calls'][-1][1]['body']=='' and len(env.state['calls'])==2


@pytest.mark.parametrize('unavailable_phase',['work','wait'])
def test_failed_history_reads_do_not_starve_healthy_completion(env,unavailable_phase):
    # R2 review proofs: both failed work baselines and failed waiting tails
    # used to occupy all eight slots until a healthy ninth turn expired.
    agents=[dict(env.agent,name='Agent'+str(n),mail_agent_id=n+1) for n in range(9)]
    env.state['agents']=agents
    for agent in agents:
        env.service.call('save',dict(subscription=env.sub,agent=agent['name'],reply_needed=False,finished=True,previews=False))
    attempts=[]
    def history(name):
        attempts.append((env.state['now'],name))
        if name!='Agent8':raise ValueError('history_unavailable')
        return {'events':env.state['events']}
    env.tick()
    if unavailable_phase=='work':
        env.service.history=history
        agents[8]['act_state']='work';env.tick()
        assert env.service.previous[push.identity(agents[8])]['baseline']=='old'
        for agent in agents[:8]:agent['act_state']='work'
        env.tick(count=2)
    else:
        for agent in agents:agent['act_state']='work'
        env.tick(count=3)
        env.service.history=history
    attempts.clear();started=env.state['now']
    env.state['events'].append(dict(id='new',kind='text',role='assistant',text='Done.'))
    for agent in agents if unavailable_phase=='wait' else agents[8:]:agent['act_state']='wait'
    env.tick(count=30)
    assert any(name=='Agent8' and now-started<=15 for now,name in attempts)
    assert len(env.state['calls'])==1 and env.state['calls'][0][1]['title']=='Agent8 — Work finished'
    assert max(sum(t==now for t,_ in attempts) for now,_ in attempts)<=8


def test_failed_question_previews_share_history_slots_with_completion_checks(env):
    agents=[dict(env.agent,name='Agent'+str(n),mail_agent_id=n+1) for n in range(9)]
    env.state['agents']=agents
    for agent in agents:
        env.service.call('save',dict(subscription=env.sub,agent=agent['name'],reply_needed=True,finished=True,previews=True))
    attempts=[]
    def history(name):
        attempts.append(name)
        if name!='Agent8':raise ValueError('history_unavailable')
        return {'events':env.state['events']}
    env.service.history=history;env.tick()
    agents[8]['act_state']='work';env.tick()
    for agent in agents[:8]:agent['act_state']='question'
    env.tick(count=2);assert attempts[-8:]==['Agent'+str(n) for n in range(8)]
    attempts.clear()
    env.state['events'].append(dict(id='new',kind='text',role='assistant',text='Done.'))
    agents[8]['act_state']='wait';env.tick()
    # The healthy baseline was read before the failed previews. Its completion
    # check now gets a slot before retrying those newer, failed preview reads.
    assert attempts[0]=='Agent8' and len(attempts)<=8
    for _ in range(5):
        before=len(env.state['calls']);env.tick();assert len(env.state['calls'])-before<=4
    assert sum(p['title']=='Agent8 — Work finished' for _,p in env.state['calls'])==1


@pytest.mark.parametrize('act,fallback,kind',[('ask','Approval requested','Reply needed'),('question','Question','Reply needed'),('wait','','Work finished')])
def test_demo_on_publishes_without_message_preview(env,act,fallback,kind):
    env.state['demo']=True;env.save(previews=True);env.tick();env.tick('work')
    env.state['events'].append(dict(id='new',kind='text',role='assistant',text='A readable private response.'))
    env.tick(act,2)
    assert len(env.state['calls'])==1
    payload=env.state['calls'][0][1]
    assert payload['title']=='SampleAgent — '+kind and payload['body']==fallback
    assert payload['agent']=='SampleAgent' and env.service.devices[next(iter(env.service.devices))]['previews'] is True
    env.tick(count=3);assert len(env.state['calls'])==1


@pytest.mark.parametrize('start',[False,True])
def test_demo_toggle_keeps_work_baseline_and_does_not_repeat_completion(env,start):
    env.state['demo']=start;env.save(previews=True);env.tick();env.tick('work')
    old=env.service.previous[push.identity(env.agent)];baseline=old['baseline']
    env.state['demo']=not start
    env.state['events'].append(dict(id='new',kind='text',role='assistant',text='The checks passed.'))
    env.tick('wait',2)
    assert env.service.previous[push.identity(env.agent)] is old and old['baseline']==baseline
    assert len(env.state['calls'])==1
    assert env.state['calls'][0][1]['body']==('The checks passed.' if start else '')
    env.state['demo']=start;env.tick(count=3)
    assert len(env.state['calls'])==1


@pytest.mark.parametrize('start',[False,True])
def test_demo_toggle_keeps_the_same_pending_retry(env,start):
    env.state['demo']=start;env.save(previews=True);env.state['code']=503;env.tick();env.tick('question',2)
    pending=next(iter(env.service.pending.values()));token=pending['token'];created=pending['created']
    old=env.service.previous[push.identity(env.agent)]
    env.state['demo']=not start;env.tick()
    assert next(iter(env.service.pending.values())) is pending
    assert pending['token']==token and pending['created']==created
    assert env.service.previous[push.identity(env.agent)] is old
    env.state['code']=201;env.tick(count=2)
    assert len(env.state['calls'])==2 and not env.service.pending and token in env.service.sent
    env.state['demo']=start;env.tick(count=3);assert len(env.state['calls'])==2


@pytest.mark.parametrize('observed_on',[False,True])
def test_presend_demo_state_controls_preview_and_display_name(env,observed_on):
    env.save(previews=True);env.tick();env.tick('work')
    env.state['events'].append(dict(id='new',kind='text',role='assistant',text='A new answer.'))
    env.tick('wait');checks=0
    def demo():
        nonlocal checks
        checks+=1
        return dict(supported=True,on=not observed_on,
                    words=['SampleAgent'],identity=dict(users=['viewer'],hosts=['viewer-host']))
    env.service.demo=demo;env.tick()
    assert checks==1 and len(env.state['calls'])==1
    payload=env.state['calls'][0][1]
    assert payload['body']==('A new answer.' if observed_on else '')
    assert payload['title']==('SampleAgent' if observed_on else '*'*11)+' — Work finished'
    assert payload['agent']=='SampleAgent'


@pytest.mark.parametrize('invalid',[
    None,[],{},dict(supported=False,on=True),dict(supported=True,on=None),
    dict(supported=1,on=False),dict(supported=True,on=0),
    TimeoutError('demo_timeout'),ConnectionResetError('demo_reset'),
    ValueError('http_503'),TypeError('bad_demo'),
])
def test_unknown_or_unsupported_demo_sends_masked_without_reset(env,invalid):
    env.save(previews=True);env.tick();env.tick('ask');checks=0
    def demo():
        nonlocal checks
        checks+=1
        if isinstance(invalid,BaseException):raise invalid
        return invalid
    env.service.demo=demo;env.tick()
    assert len(env.state['calls'])==1
    payload=env.state['calls'][0][1]
    assert payload['title']=='SampleAgent — Reply needed'
    assert payload['body']=='Approval requested'
    assert payload['agent']=='SampleAgent'
    assert env.service.previous and not env.service.pending
    assert checks==1
    env.tick(count=2)
    env.service.demo=lambda:dict(supported=True,on=False)
    env.tick(count=2)
    assert len(env.state['calls'])==1


def test_idle_tick_never_probes_demo(env):
    checks=[]
    env.service.demo=lambda:checks.append(1) or dict(supported=True,on=False)
    env.tick(count=3)
    assert checks==[]


@pytest.mark.parametrize('failure',[None,dict(supported=False,on=False),TimeoutError('demo_timeout'),ValueError('http_503')])
def test_unknown_demo_preserves_work_baseline_and_hides_preview(env,failure):
    env.save(previews=True);env.tick();env.tick('work')
    old=env.service.previous[push.identity(env.agent)];baseline=old['baseline']
    def demo():
        if isinstance(failure,BaseException):raise failure
        return failure
    env.service.demo=demo
    env.state['events'].append(dict(id='new',kind='text',role='assistant',text='Private finished text.'))
    env.tick('wait',2)
    assert env.service.previous[push.identity(env.agent)] is old and old['baseline']==baseline
    assert len(env.state['calls'])==1
    payload=env.state['calls'][0][1]
    assert payload['title']=='SampleAgent — Work finished' and payload['body']==''
    assert payload['agent']=='SampleAgent'
    env.service.demo=lambda:dict(supported=True,on=False)
    env.tick(count=3)
    assert len(env.state['calls'])==1


def test_flapping_demo_keeps_single_pending_retry_and_delivers_once(env):
    env.save(previews=True);env.state['code']=503
    sequence=[False,None,True,TimeoutError('timeout'),False]
    index=[0]
    def demo():
        value=sequence[index[0]%len(sequence)];index[0]+=1
        if isinstance(value,BaseException):raise value
        return dict(supported=True,on=value)
    env.service.demo=demo
    env.tick();env.tick('work')
    env.state['events'].append(dict(id='new',kind='text',role='assistant',text='Private question.'))
    env.tick('question',2)
    pending=next(iter(env.service.pending.values()));token=pending['token'];created=pending['created']
    old=env.service.previous[push.identity(env.agent)]
    env.tick()
    assert next(iter(env.service.pending.values())) is pending
    assert pending['token']==token and pending['created']==created
    assert env.service.previous[push.identity(env.agent)] is old
    env.state['code']=201;env.service.demo=lambda:None
    env.tick(count=2)
    assert not env.service.pending and token in env.service.sent
    assert env.state['calls'][-1][1]['title']=='SampleAgent — Reply needed'
    assert env.state['calls'][-1][1]['body']=='Question'
    before=len(env.state['calls'])
    env.service.demo=lambda:dict(supported=True,on=False)
    env.tick(count=3)
    assert len(env.state['calls'])==before


def test_continuous_unknown_demo_delivers_work_finished_and_sticker_once(env):
    env.save(previews=True)
    env.service.demo=lambda:dict(supported=False,on=False)
    page=dict(status=200,revision=1,items=[])
    env.service.stickers=lambda:page
    env.service.sticker_pending=lambda key:dict(status=200,pending=True)
    env.tick();env.tick('work')
    page.update(revision=2,items=[dict(revision=2,key='a'*32,question='Private sticker question')])
    env.state['events'].append(dict(id='new',kind='text',role='assistant',text='Private answer.'))
    env.tick('wait',2)
    sticker_calls=[p for _,p in env.state['calls'] if p.get('kind')=='sticker']
    work_calls=[p for _,p in env.state['calls'] if p.get('kind')!='sticker']
    assert len(sticker_calls)==1
    assert sticker_calls[0]==dict(kind='sticker',title='ORRERY',body='Reply needed',tag=sticker_calls[0]['tag'])
    assert len(work_calls)==1
    assert work_calls[0]['title']=='SampleAgent — Work finished' and work_calls[0]['body']==''
    env.service.demo=lambda:dict(supported=True,on=False)
    env.tick(count=3)
    assert len(env.state['calls'])==2


def test_unknown_demo_is_probed_at_most_once_per_tick(env):
    env.save(previews=True);_,sub=recipient('b')
    env.service.call('save',dict(subscription=sub,agent='SampleAgent',reply_needed=True,finished=False,previews=True))
    page=dict(status=200,revision=1,items=[])
    env.service.stickers=lambda:page
    env.service.sticker_pending=lambda key:dict(status=200,pending=True)
    env.tick();env.tick('ask')
    page.update(revision=2,items=[dict(revision=2,key='b'*32,question='Private sticker')])
    checks=[]
    def failing_demo():checks.append(1);raise TimeoutError('demo_timeout')
    env.service.demo=failing_demo
    env.tick()
    assert len(checks)==1
    assert len(env.state['calls'])==4
    for _,payload in env.state['calls']:
        if payload.get('kind')=='sticker':
            assert payload['title']=='ORRERY' and payload['body']=='Reply needed'
        else:
            assert payload['title']=='SampleAgent — Reply needed' and payload['body']=='Approval requested'


def test_presend_demo_failure_reuses_masked_fallback_for_remaining_devices(env):
    env.save(previews=True)
    for suffix in ('b','c'):
        _,sub=recipient(suffix)
        env.service.call('save',dict(subscription=sub,agent='SampleAgent',reply_needed=True,finished=False,previews=True))
    env.tick();env.tick('ask')
    checks=[]
    def demo():
        checks.append(1)
        if len(checks)==1:return dict(supported=True,on=False)
        raise TimeoutError('demo_timeout')
    env.service.demo=demo
    env.tick()
    assert len(checks)==2
    assert len(env.state['calls'])==3
    assert env.state['calls'][0][1]['title']=='SampleAgent — Reply needed'
    assert all(p['title']=='SampleAgent — Reply needed' and p['body']=='Approval requested' for _,p in env.state['calls'][1:])


@pytest.mark.parametrize('failure',[None,TimeoutError('demo_timeout')])
def test_sleep_inside_failing_demo_check_resets_and_sends_nothing(env,failure):
    env.tick();env.tick('ask')
    checks=0
    def demo():
        nonlocal checks
        checks+=1
        env.state['now']+=300
        if isinstance(failure,BaseException):raise failure
        return failure
    env.service.demo=demo
    env.tick()
    assert checks==1 and not env.state['calls'] and not env.service.previous and not env.service.pending


def test_closed_cockpit_demo_client_delivers_masked_notification(env):
    import socket
    sock=socket.socket();sock.bind(('127.0.0.1',0));port=sock.getsockname()[1];sock.close()
    env.save(previews=True)
    env.service.demo=relay.DemoClient(port).status
    env.tick();env.tick('ask',2)
    assert len(env.state['calls'])==1
    payload=env.state['calls'][0][1]
    assert payload['title']=='SampleAgent — Reply needed'
    assert payload['body']=='Approval requested'
    assert payload['agent']=='SampleAgent'


@pytest.mark.parametrize('close_at',['mid_work','start'])
def test_closed_cockpit_delivers_bodyless_work_finished_once_and_recovers(env,close_at):
    import socket
    from dashboard import mobile_history
    sock=socket.socket();sock.bind(('127.0.0.1',0));port=sock.getsockname()[1];sock.close()
    hist_closed=mobile_history.HistoryClient(port).page
    demo_closed=relay.DemoClient(port).status
    hist_open=env.service.history
    demo_open=env.service.demo
    env.save(previews=True)
    if close_at=='start':
        env.service.history=hist_closed
        env.service.demo=demo_closed
    env.tick();env.tick('work')
    if close_at=='start':
        assert env.service.previous[push.identity(env.agent)]['baseline'] is None
    else:
        env.service.history=hist_closed
        env.service.demo=demo_closed
    env.state['events'].append(dict(id='new',kind='text',role='assistant',text='Private done text.'))
    env.tick('wait',2)
    # (a)/(b) Work finished arrives once without body while cockpit is closed.
    assert len(env.state['calls'])==1
    payload=env.state['calls'][0][1]
    assert payload['title']=='SampleAgent — Work finished'
    assert payload['body']==''
    assert payload['agent']=='SampleAgent'
    # (c) Reopening cockpit while still waiting does not send a second notification.
    env.service.history=hist_open
    env.service.demo=demo_open
    env.tick(count=3)
    assert len(env.state['calls'])==1
    # (d) Next work turn after recovery delivers normally with preview.
    env.tick('work')
    env.state['events'].append(dict(id='next',kind='text',role='assistant',text='Next finished text.'))
    env.tick('wait',2)
    assert len(env.state['calls'])==2
    assert env.state['calls'][1][1]['title']=='SampleAgent — Work finished'
    assert env.state['calls'][1][1]['body']=='Next finished text.'


@pytest.mark.parametrize('code',['history_slow','history_unavailable','history_unreadable'])
def test_non_closed_history_errors_do_not_send_work_finished(env,code):
    from dashboard import mobile_history
    env.save(previews=True);env.tick();env.tick('work')
    def fail(_name):
        raise mobile_history.HistoryUnavailable(code)
    env.service.history=fail
    env.tick('wait',5)
    assert env.state['calls']==[]


def test_slow_history_reads_stop_before_staleness_and_keep_reply_needed(env):
    from dashboard import mobile_history
    agents=[
        dict(env.agent,name='Slow0',mail_agent_id=1,act_state='wait'),
        dict(env.agent,name='Slow1',mail_agent_id=2,act_state='wait'),
        dict(env.agent,name='AskAgent',mail_agent_id=3,act_state='wait'),
    ]
    env.state['agents']=agents
    for agent in agents:
        env.service.call('save',dict(subscription=env.sub,agent=agent['name'],reply_needed=True,finished=True,previews=False))
    env.tick()
    agents[2]['act_state']='ask'
    env.tick()
    reads=[]
    def slow_history(name):
        reads.append(name)
        env.state['now']+=15
        raise mobile_history.HistoryUnavailable('history_slow')
    def slow_demo():
        env.state['now']+=2
        raise TimeoutError('demo_timeout')
    env.service.history=slow_history
    env.service.demo=slow_demo
    agents[0]['act_state']=agents[1]['act_state']='work'
    env.tick()
    assert len(env.state['calls'])==1
    assert len(reads)==1
    assert env.state['calls'][0][1]['title']=='AskAgent — Reply needed'
    assert env.state['calls'][0][1]['body']=='Approval requested'


def test_closed_cockpit_delivers_work_finished_for_more_than_eight_agents(env):
    from dashboard import mobile_history
    agents=[dict(env.agent,name=f'Agent{i}',mail_agent_id=i+1,act_state='wait') for i in range(12)]
    env.state['agents']=agents
    for agent in agents:
        env.service.call('save',dict(subscription=env.sub,agent=agent['name'],reply_needed=False,finished=True,previews=False))
    reads=[]
    def closed_history(name):
        reads.append(name)
        raise mobile_history.HistoryUnavailable('history_unavailable',closed=True)
    env.service.history=closed_history
    env.service.demo=lambda:None
    env.tick()
    for agent in agents:agent['act_state']='work'
    env.tick()
    reads.clear()
    for agent in agents:agent['act_state']='wait'
    env.tick(count=2)
    wait_reads=len(reads)
    env.tick(count=3)
    titles={p['title'] for _,p in env.state['calls']}
    assert len(env.state['calls'])==12
    assert wait_reads==2
    assert titles=={f'Agent{i} — Work finished' for i in range(12)}
    assert all(p['body']=='' for _,p in env.state['calls'])


def test_demo_is_rechecked_for_each_device_in_the_same_tick(env):
    env.save(previews=True);_,sub=recipient('b')
    env.service.call('save',dict(subscription=sub,agent='SampleAgent',reply_needed=True,finished=False,previews=True))
    env.tick();env.tick('work')
    env.state['events'].append(dict(id='new',kind='text',role='assistant',text='A new question.'))
    def sender(sub,payload,*_):
        env.state['calls'].append((sub,copy.deepcopy(payload)));env.state['demo']=True;return 201
    env.service.sender=sender;env.tick('question',2)
    assert [p['body'] for _,p in env.state['calls']]==['A new question.','Question']


DEMO_NAME_CASES=[
    ('SampleAgent',dict(words=['private'],identity=dict(hosts=['viewer-host'])),'SampleAgent'),
    ('SampleAgent',dict(words=['sampleagent']),'*'*11),
    ('SampleAgent',dict(words=['Sample']),'SampleAgent'),
    ('Sample-Agent',dict(words=['Sample']),'******-Agent'),
    ('Sample-Agent',dict(identity=dict(hosts=['Sample'])),'Sample-Agent'),
    ('Lab_SampleAgent',dict(identity=dict(hosts=['SampleAgent'])),'Lab_'+'*'*11),
    ('Lab_SampleAgent',dict(words=['SampleAgent']),'Lab_SampleAgent'),
    ('SampleAgent2',dict(words=['SampleAgent']),'SampleAgent2'),
    ('SampleAgent',dict(words=['SampleAgent','Sample']),'*'*11),
    ('SampleAgent',dict(identity=dict(users=['SampleAgent'])),'SampleAgent'),
    ('Alpha-Beta',dict(words=['Alpha-Beta','Alpha']),'*'*10),
    ('Alpha_Beta',dict(words=['Alpha_Beta'],identity=dict(hosts=['Alpha'])),'*****_Beta'),
    ('KaAgent',dict(words=['Ka']),'**Agent'),
    ('SampleAgent',dict(words=[' sampleagent ','SAMPLEAGENT']),'*'*11),
    ('X-SampleAgent',dict(words=['-Sample']),'X*******Agent'),
]


@pytest.mark.parametrize('name,settings,expected',DEMO_NAME_CASES)
def test_notification_name_uses_phone_demo_boundaries(name,settings,expected):
    assert push.demo_name(name,dict(on=True,**settings))==expected
    assert push.demo_name(name,dict(on=False,**settings))==name


def test_uuid_instance_id_identity_matches_projection_and_rejects_malformed():
    from dashboard.mobile_projection import project_agent
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    hex_str='4ae7652e8db94382888ba2b966981be8'
    raw_uuid={'name':'SampleAgent','mail_instance_id':uuid_str,'mail_agent_id':7}
    raw_hex={'name':'SampleAgent','mail_instance_id':hex_str,'mail_agent_id':7}
    projected=project_agent(raw_uuid)
    assert projected['mail_instance_id']==hex_str
    assert push.identity(raw_uuid)==push.identity(raw_hex)==push.identity(projected)==push.digest([hex_str,7])
    for invalid in (
        {'name':'SampleAgent','mail_instance_id':uuid_str.upper(),'mail_agent_id':7},
        {'name':'SampleAgent','mail_instance_id':'not-a-uuid','mail_agent_id':7},
        {'name':'SampleAgent','mail_instance_id':uuid_str,'mail_agent_id':None},
        {'name':'SampleAgent','mail_instance_id':uuid_str,'mail_agent_id':True},
        {'name':'SampleAgent','mail_instance_id':uuid_str,'mail_agent_id':0},
    ):
        assert push.identity(invalid) is None


def test_mixed_uuid_and_non_mail_roster_allows_valid_agent_toggle_and_delivery(tmp_path):
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    hex_str='4ae7652e8db94382888ba2b966981be8'
    raw_roster={
        'scope_mode':'instance',
        'mail_instance_id':uuid_str,
        'agents':[
            {'name':'SampleAgent','mail_instance_id':uuid_str,'mail_agent_id':1,
             'running':True,'act_state':'wait','retired':False,'created':10},
            {'name':'HelperSession','mail_instance_id':uuid_str,'mail_agent_id':None,
             'running':True,'act_state':'','retired':False,'created':11},
            {'name':'BrokenRow','mail_instance_id':'BAD-ID','mail_agent_id':2,
             'running':True,'act_state':'work','retired':False,'created':12},
        ],
    }
    events=[{'id':'old','kind':'text','role':'assistant','text':'Previous result.'}]
    calls=[]
    now=[100]
    roster_calls=[0]
    def load_roster():
        roster_calls[0]+=1
        return push.project_roster(raw_roster)
    service=push.PushService(
        tmp_path/'push','owner@example.test','https://phone.example.ts.net:9443',
        load_roster,
        lambda name:{'events':events},
        lambda:{'on':False,'supported':True},
        enabled=True,
        sender=lambda sub,payload,*_:(calls.append(copy.deepcopy(payload)),201)[1],
        ready=lambda:True,
        clock=lambda:now[0],
    )
    service.public_key()
    _,sub=recipient()

    projected=push.project_roster(raw_roster)
    by_name={a['name']:a for a in projected}
    assert push.identity(by_name['SampleAgent'])==push.digest([hex_str,1])
    assert push.identity(by_name['HelperSession']) is None
    assert push.identity(by_name['BrokenRow']) is None

    saved=service.call('save',{'subscription':sub,'agent':'SampleAgent',
                               'reply_needed':True,'finished':True,'previews':False})
    assert saved=={'enabled':True,'reply_needed':True,'finished':True,'previews':False}
    assert push.digest([hex_str,1]) in next(iter(service.devices.values()))['agents']

    for unavailable in ('HelperSession','BrokenRow'):
        before=roster_calls[0]
        assert service.call('status',{'subscription':sub,'agent':unavailable})=={
            'enabled':True,'reply_needed':True,'finished':False,'previews':False}
        assert roster_calls[0]==before
        with pytest.raises(push.PushError,match='agent_unavailable'):
            service.call('save',{'subscription':sub,'agent':unavailable,
                                 'reply_needed':True,'finished':True,'previews':False})

    for act in ('wait','work'):
        raw_roster['agents'][0]['act_state']=act
        now[0]+=5;service.tick()
    events.append({'id':'new','kind':'text','role':'assistant','text':'Finished.'})
    raw_roster['agents'][0]['act_state']='wait'
    for _ in range(2):
        now[0]+=5;service.tick()
    assert len(calls)==1 and calls[0]['title']=='SampleAgent — Work finished'

    toggled_off=service.call('save',{'subscription':sub,'agent':'SampleAgent',
                                     'reply_needed':True,'finished':False,'previews':False})
    assert toggled_off['finished'] is False


def test_duplicate_mail_identity_isolates_colliding_rows_without_stopping_push(tmp_path):
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    hex_str='4ae7652e8db94382888ba2b966981be8'
    raw_roster={
        'scope_mode':'instance',
        'mail_instance_id':uuid_str,
        'agents':[
            {'name':'Alpha','mail_instance_id':uuid_str,'mail_agent_id':7,
             'running':True,'act_state':'ask','retired':False,'created':1},
            {'name':'Broken','mail_instance_id':uuid_str,'mail_agent_id':7,
             'running':True,'act_state':'ask','retired':False,'created':2},
            {'name':'Beta','mail_instance_id':uuid_str,'mail_agent_id':8,
             'running':True,'act_state':'wait','retired':False,'created':3},
        ],
    }
    calls=[]
    now=[100]
    service=push.PushService(
        tmp_path/'push','owner@example.test','https://phone.example.ts.net:9443',
        lambda:push.project_roster(raw_roster),
        lambda name:{'events':[{'id':'old','kind':'text','role':'assistant','text':'Old.'}]},
        lambda:{'on':False,'supported':True},
        enabled=True,
        sender=lambda sub,payload,*_:(calls.append(copy.deepcopy(payload)),201)[1],
        ready=lambda:True,
        clock=lambda:now[0],
    )
    service.public_key()
    _,sub=recipient()

    projected=push.project_roster(raw_roster)
    by_name={a['name']:a for a in projected}
    assert push.identity(by_name['Alpha']) is None
    assert push.identity(by_name['Broken']) is None
    assert push.identity(by_name['Beta'])==push.digest([hex_str,8])

    for blocked in ('Alpha','Broken'):
        with pytest.raises(push.PushError,match='agent_unavailable'):
            service.call('save',{'subscription':sub,'agent':blocked,
                                 'reply_needed':True,'finished':True,'previews':False})

    saved=service.call('save',{'subscription':sub,'agent':'Beta',
                               'reply_needed':True,'finished':True,'previews':False})
    assert saved['finished'] is True

    now[0]+=5;service.tick()
    raw_roster['agents'][2]['act_state']='ask'
    for _ in range(2):
        now[0]+=5;service.tick()
    assert [p['title'] for _,p in enumerate(calls)]==['Beta — Reply needed']

    # Defense-in-depth: even if a custom roster bypasses project_roster with colliding I/A,
    # colliding rows remain isolated while Beta continues to work.
    direct_roster_calls=[0]
    def direct_roster():
        direct_roster_calls[0]+=1
        return raw_roster['agents']
    direct_service=push.PushService(
        tmp_path/'push2','owner@example.test','https://phone.example.ts.net:9443',
        direct_roster,
        lambda name:{'events':[]},
        lambda:{'on':False,'supported':True},
        enabled=True,
        sender=lambda *_:201,
        ready=lambda:True,
        clock=lambda:now[0],
    )
    direct_service.public_key()
    assert direct_service.call('status',{'subscription':sub,'agent':'Alpha'})=={
        'enabled':False,'reply_needed':True,'finished':False,'previews':False}
    assert direct_service.call('status',{'subscription':sub,'agent':'Beta'})['enabled'] is False
    assert direct_roster_calls[0]==0
    with pytest.raises(push.PushError,match='agent_unavailable'):
        direct_service.call('save',{'subscription':sub,'agent':'Alpha',
                                    'reply_needed':True,'finished':True,'previews':False})
    assert direct_service.call('save',{'subscription':sub,'agent':'Beta',
                                       'reply_needed':True,'finished':True,'previews':False})['finished'] is True


def test_scoped_instance_and_explicit_null_mail_fields_never_mint_legacy_push_id():
    cases=[
        {'scope_mode':'instance','agents':[{'name':'Helper','running':True}]},
        {'scope_mode':'instance','mail_instance_id':None,'agents':[{'name':'Helper','running':True}]},
        {'scope_mode':'project','agents':[{'name':'Helper','running':True,'mail_instance_id':None}]},
        {'agents':[{'name':'Helper','running':True,'mail_agent_id':None}]},
    ]
    for raw in cases:
        projected=push.project_roster(raw)
        assert '_push_id' not in projected[0]
        assert push.identity(projected[0]) is None


def test_stale_pre_cutover_keys_at_agent_limit_are_reclaimed_on_save(tmp_path):
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    hex_str='4ae7652e8db94382888ba2b966981be8'
    active_roster=[
        {'name':'Agent0','mail_instance_id':uuid_str,'mail_agent_id':1,
         'running':True,'act_state':'wait','retired':False},
        {'name':'NewAgent','mail_instance_id':uuid_str,'mail_agent_id':200,
         'running':True,'act_state':'wait','retired':False},
    ]
    service=push.PushService(
        tmp_path/'push','owner@example.test','https://phone.example.ts.net:9443',
        lambda:push.project_roster({'scope_mode':'instance','mail_instance_id':uuid_str,'agents':active_roster}),
        lambda name:{'events':[]},
        lambda:{'on':False,'supported':True},
        enabled=True,sender=lambda *_:201,ready=lambda:True,
    )
    service.public_key()
    _,sub=recipient()
    device_id=push.digest(sub['endpoint'])

    def seed_legacy_128():
        legacy={push.digest(['legacy','/old/project',f'Agent{i}']):f'Agent{i}' for i in range(push.MAX_AGENTS)}
        service.devices[device_id]={'subscription':sub,'reply_needed':True,'previews':False,'agents':legacy}
        service._save()

    # 1. Turning Agent0 OFF removes its stale legacy key.
    seed_legacy_128()
    off=service.call('save',{'subscription':sub,'agent':'Agent0',
                             'reply_needed':True,'finished':False,'previews':False})
    assert off['finished'] is False
    assert len(service.devices[device_id]['agents'])==push.MAX_AGENTS-1
    assert 'Agent0' not in service.devices[device_id]['agents'].values()

    # 2. Turning Agent0 ON at 128 legacy keys replaces its stale legacy key without agent_limit.
    seed_legacy_128()
    on=service.call('save',{'subscription':sub,'agent':'Agent0',
                            'reply_needed':True,'finished':True,'previews':False})
    assert on['finished'] is True
    assert push.digest([hex_str,1]) in service.devices[device_id]['agents']
    assert push.digest(['legacy','/old/project','Agent0']) not in service.devices[device_id]['agents']
    assert len(service.devices[device_id]['agents'])==push.MAX_AGENTS

    # 3. Selecting an unrelated brand-new agent at 128 entries does not evict other agents'
    # subscriptions; freeing a slot via explicit OFF on an existing agent unblocks it.
    seed_legacy_128()
    before_keys=dict(service.devices[device_id]['agents'])
    with pytest.raises(push.PushError,match='agent_limit'):
        service.call('save',{'subscription':sub,'agent':'NewAgent',
                             'reply_needed':True,'finished':True,'previews':False})
    assert service.devices[device_id]['agents']==before_keys
    service.call('save',{'subscription':sub,'agent':'Agent0',
                         'reply_needed':True,'finished':False,'previews':False})
    new_on=service.call('save',{'subscription':sub,'agent':'NewAgent',
                                'reply_needed':True,'finished':True,'previews':False})
    assert new_on['finished'] is True
    assert push.digest([hex_str,200]) in service.devices[device_id]['agents']
    assert len(service.devices[device_id]['agents'])==push.MAX_AGENTS

    # 4. 128 genuinely active agents still enforce agent_limit for a 129th active agent.
    active_roster[:]=[
        {'name':f'Live{i}','mail_instance_id':uuid_str,'mail_agent_id':i+1,
         'running':True,'act_state':'wait','retired':False}
        for i in range(push.MAX_AGENTS+1)
    ]
    service.devices[device_id]['agents']={
        push.digest([hex_str,i+1]):f'Live{i}' for i in range(push.MAX_AGENTS)
    }
    service._save()
    with pytest.raises(push.PushError,match='agent_limit'):
        service.call('save',{'subscription':sub,'agent':f'Live{push.MAX_AGENTS}',
                             'reply_needed':True,'finished':True,'previews':False})


def test_absent_or_null_id_agent_subscription_is_never_evicted_by_other_agent_save(tmp_path):
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    hex_str='4ae7652e8db94382888ba2b966981be8'
    full_roster=[
        {'name':f'Live{i}','mail_instance_id':uuid_str,'mail_agent_id':i+1,
         'running':True,'act_state':'wait','retired':False}
        for i in range(push.MAX_AGENTS+1)
    ]
    current_roster=[list(full_roster)]
    def load_service():
        return push.PushService(
            tmp_path/'push','owner@example.test','https://phone.example.ts.net:9443',
            lambda:push.project_roster({'scope_mode':'instance','mail_instance_id':uuid_str,'agents':current_roster[0]}),
            lambda name:{'events':[]},
            lambda:{'on':False,'supported':True},
            enabled=True,sender=lambda *_:201,ready=lambda:True,
        )
    service=load_service()
    service.public_key()
    _,sub=recipient()
    device_id=push.digest(sub['endpoint'])
    live0_key=push.digest([hex_str,1])
    service.devices[device_id]={
        'subscription':sub,'reply_needed':True,'previews':False,
        'agents':{push.digest([hex_str,i+1]):f'Live{i}' for i in range(push.MAX_AGENTS)},
    }
    service._save()

    # Case A: Live0 temporarily drops out of the roster (e.g., outside 30-day window).
    # Trying to subscribe Live128 must fail with agent_limit without evicting Live0.
    current_roster[0]=full_roster[1:]
    with pytest.raises(push.PushError,match='agent_limit'):
        service.call('save',{'subscription':sub,'agent':f'Live{push.MAX_AGENTS}',
                             'reply_needed':True,'finished':True,'previews':False})
    assert live0_key in service.devices[device_id]['agents']

    # Case B: Live0 transiently loses its mail_agent_id. Still never evicted.
    current_roster[0]=[{**full_roster[0],'mail_agent_id':None},*full_roster[1:]]
    with pytest.raises(push.PushError,match='agent_limit'):
        service.call('save',{'subscription':sub,'agent':f'Live{push.MAX_AGENTS}',
                             'reply_needed':True,'finished':True,'previews':False})
    assert live0_key in service.devices[device_id]['agents']

    # After Live0 returns and service reloads from disk, finished remains True.
    current_roster[0]=list(full_roster)
    reloaded=load_service()
    assert reloaded.call('status',{'subscription':sub,'agent':'Live0'})['finished'] is True


def test_phone_model_receipt_only_once_for_all_registered_devices(env):
    _,other=recipient('b')
    env.save(subscription=other,reply_needed=False,finished=False)
    env.state['demo']=True
    ticket='b'*32
    events=[dict(ticket='a'*32,phase='done',message='Loaded · verified')]
    env.service.model_results=lambda:events
    env.tick()
    assert not env.state['calls']  # A desktop operation.
    original=(env.service.root/'subscriptions.json').read_bytes()
    env.service.track_model('',ticket)
    events.append(dict(ticket=ticket,phase='load',message='Loading'))
    env.tick()
    assert not env.state['calls']
    events.append(dict(ticket=ticket,phase='done',message='Unloaded · verified'))
    env.tick(count=4)
    assert len(env.state['calls'])==2
    for _,payload in env.state['calls']:
        assert payload['body']=='Unloaded · verified' and payload['kind']=='model'
        assert set(payload)=={'title','body','tag','kind'}
    assert (env.service.root/'subscriptions.json').read_bytes()==original


def test_model_receipt_timeout_and_private_error(env):
    env.service.track_model('','a'*32)
    env.service.model_results=lambda:[dict(ticket='a'*32,phase='error',message='secret')]
    env.tick()
    env.service.track_model('','b'*32)
    env.state['now']+=400
    env.tick(count=2)
    assert [data['body'] for _,data in env.state['calls']]==['Result unconfirmed. Check server status.']*2


@pytest.mark.parametrize('machine',['','laptop'])
def test_relay_tracks_only_accepted_phone_control(env,monkeypatch,machine):
    from test_mobile_multimachine_strip_and_reader import _mobile_req, _Store
    cfg=relay.Config('owner@example.test','https://viewer.example.ts.net:9443',
                     input_enabled=True,phone_policy_reviewed=True,history_enabled=True,push_enabled=True)
    monkeypatch.setattr(env.service,'start',lambda:None)
    reader=relay.make_server(cfg,store=_Store(),push_service=env.service,test_port=0)
    ticket='a'*32
    path='/view/peer-relay/laptop/api/model-control' if machine else '/view/model-control'
    with serving(reader) as port:
        for status in (409,202):
            raw=json.dumps(dict(ticket=ticket)).encode()
            monkeypatch.setattr(reader.mobile_upstream,'models',lambda payload:(status,raw))
            monkeypatch.setattr(reader.mobile_upstream,'peer_relay',lambda *a,**kw:(status,'application/json',raw))
            assert _mobile_req(port,path,method='POST',body=json.dumps(dict(token='b'*64)).encode())[0]==status
            assert ((machine,ticket) in env.service.model_jobs)==(status==202)


@pytest.mark.parametrize('remote,retry',[(False,True),(True,True),(True,False)])
def test_model_completion_survives_roster_gap(env, remote, retry):
    _,other=recipient('b')
    env.save(subscription=other,finished=False)
    service=env.service
    ticket='d'*32
    rows=[dict(ticket=ticket,phase='done',message='Loaded · verified')]
    service.track_model('laptop' if remote else '',ticket)
    if remote:
        service.peers=lambda:dict(machines=[dict(slug='laptop',fresh=True,agents=[],model_results=rows)])
        env.tick()
        service.peer_thread.join(5)
        assert not env.state['calls']
    else:
        service.model_results=lambda:rows
    if retry:
        env.state['code']=503
        env.tick()
        assert len(env.state['calls'])==2
    service.live_roster=lambda: (_ for _ in ()).throw(OSError('temporary'))
    env.tick()
    service.live_roster=None
    env.state['code']=201
    env.tick(count=6)
    assert len(env.state['calls'])==(4 if retry else 2)
    assert {sub['endpoint'] for sub,_ in env.state['calls'][-2:]}=={other['endpoint'],env.sub['endpoint']}


@pytest.mark.parametrize('code',[404,410])
def test_last_expired_device_cancels_model_jobs(env,code):
    env.service.track_model('','c'*32)
    env.state['code']=code
    env.tick('wait')
    env.tick('ask',3)
    assert not env.service.devices and not env.service.model_jobs
