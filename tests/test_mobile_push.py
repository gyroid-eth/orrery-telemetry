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


@pytest.mark.parametrize('reason',['unknown_demo','unsupported_demo','sleep','generation','missing_agent'])
def test_unknown_demo_resume_generation_and_lost_roster_reset_baseline(env,reason):
    env.tick();env.tick('work');env.state['events'].append(dict(id='new',role='assistant',kind='text',text='Done.'))
    if reason=='unknown_demo':env.state['demo']=None;env.tick();env.state['demo']=False
    elif reason=='unsupported_demo':env.state['demo_supported']=False;env.tick();env.state['demo_supported']=True
    elif reason=='sleep':env.state['now']+=60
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
    env.state['now']+=push.ROSTER_CACHE_TTL+1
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
    env.state['now']+=push.ROSTER_CACHE_TTL+1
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
        if checks==2:env.state['now']+=300
        return {'supported':True,'on':False}
    env.service.demo=demo;env.tick()
    assert checks==2 and not env.state['calls'] and not env.service.previous and not env.service.pending


def test_pending_expiry_uses_each_sends_current_time(env):
    # Keep the current roster fresh while a prior retry reaches its own TTL.
    env.state['code']=503;env.tick();env.tick('ask',2)
    for event in env.service.pending.values():
        event['created']=env.state['now']-110;event['due']=env.state['now']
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
    env.state['now']+=push.ROSTER_CACHE_TTL+1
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
    env.state['now']+=push.ROSTER_CACHE_TTL+1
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
        return dict(supported=True,on=observed_on if checks==1 else not observed_on,
                    words=['SampleAgent'],identity=dict(users=['viewer'],hosts=['viewer-host']))
    env.service.demo=demo;env.tick()
    assert checks==2 and len(env.state['calls'])==1
    payload=env.state['calls'][0][1]
    assert payload['body']==('A new answer.' if observed_on else '')
    assert payload['title']==('SampleAgent' if observed_on else '*'*11)+' — Work finished'
    assert payload['agent']=='SampleAgent'


@pytest.mark.parametrize('phase',['observe','presend'])
@pytest.mark.parametrize('invalid',[None,[],{},dict(supported=False,on=True),dict(supported=True,on=None),dict(supported=1,on=False),dict(supported=True,on=0)])
def test_unknown_or_unsupported_demo_still_suppresses_and_resets(env,phase,invalid):
    env.tick();env.tick('ask');checks=0
    def demo():
        nonlocal checks
        checks+=1
        return dict(supported=True,on=False) if phase=='presend' and checks==1 else invalid
    env.service.demo=demo;env.tick()
    assert not env.state['calls'] and not env.service.pending and not env.service.previous
    assert checks==(2 if phase=='presend' else 1)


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
    service=push.PushService(
        tmp_path/'push','owner@example.test','https://phone.example.ts.net:9443',
        lambda:push.project_roster(raw_roster),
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
        with pytest.raises(push.PushError,match='agent_unavailable'):
            service.call('status',{'subscription':sub,'agent':unavailable})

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
    direct_service=push.PushService(
        tmp_path/'push2','owner@example.test','https://phone.example.ts.net:9443',
        lambda:raw_roster['agents'],
        lambda name:{'events':[]},
        lambda:{'on':False,'supported':True},
        enabled=True,
        sender=lambda *_:201,
        ready=lambda:True,
        clock=lambda:now[0],
    )
    direct_service.public_key()
    with pytest.raises(push.PushError,match='agent_unavailable'):
        direct_service.call('status',{'subscription':sub,'agent':'Alpha'})
    assert direct_service.call('status',{'subscription':sub,'agent':'Beta'})['enabled'] is False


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
    now=[1000.0]
    service=push.PushService(
        tmp_path/'push','owner@example.test','https://phone.example.ts.net:9443',
        lambda:push.project_roster({'scope_mode':'instance','mail_instance_id':uuid_str,'agents':active_roster}),
        lambda name:{'events':[]},
        lambda:{'on':False,'supported':True},
        enabled=True,sender=lambda *_:201,ready=lambda:True,clock=lambda:now[0],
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
    now[0]+=push.ROSTER_CACHE_TTL+1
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
    now=[1000.0]
    def load_service():
        return push.PushService(
            tmp_path/'push','owner@example.test','https://phone.example.ts.net:9443',
            lambda:push.project_roster({'scope_mode':'instance','mail_instance_id':uuid_str,'agents':current_roster[0]}),
            lambda name:{'events':[]},
            lambda:{'on':False,'supported':True},
            enabled=True,sender=lambda *_:201,ready=lambda:True,clock=lambda:now[0],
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
    now[0]+=push.ROSTER_CACHE_TTL+1
    with pytest.raises(push.PushError,match='agent_limit'):
        service.call('save',{'subscription':sub,'agent':f'Live{push.MAX_AGENTS}',
                             'reply_needed':True,'finished':True,'previews':False})
    assert live0_key in service.devices[device_id]['agents']

    # After Live0 returns and service reloads from disk, finished remains True.
    current_roster[0]=list(full_roster)
    reloaded=load_service()
    assert reloaded.call('status',{'subscription':sub,'agent':'Live0'})['finished'] is True


def test_warm_cache_from_observer_tick_with_slow_agents_returns_fast(tmp_path):
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    calls=[]
    def slow_roster():
        calls.append(time.monotonic())
        time.sleep(7.0)
        return push.project_roster({
            'scope_mode':'instance','mail_instance_id':uuid_str,
            'agents':[{'name':'SampleAgent','mail_instance_id':uuid_str,'mail_agent_id':1,
                       'running':True,'act_state':'wait','retired':False,'created':1}],
        })
    service=push.PushService(
        tmp_path/'push','owner@example.test','https://phone.example.ts.net:9443',
        slow_roster,lambda name:{'events':[]},lambda:{'on':False,'supported':True},
        enabled=True,sender=lambda *_:201,ready=lambda:True,
    )
    service.public_key()
    _,sub=recipient()

    # Even with 0 devices enabled, observer tick warms a cold roster cache once
    # and skips refetching while the cached snapshot remains fresh.
    service.tick()
    assert len(calls)==1
    service.tick()
    assert len(calls)==1

    config=relay.Config(service.owner,service.origin)
    server=relay.make_server(config,push_service=service,test_port=0)
    headers={'Host':'phone.example.ts.net:9443','Tailscale-User-Login':service.owner,
             'Origin':service.origin,'Content-Type':'application/json'}

    def post(op,payload):
        con=http.client.HTTPConnection('127.0.0.1',port,timeout=4)
        try:
            con.request('POST','/view/push/'+op,body=json.dumps(payload).encode(),headers=headers)
            response=con.getresponse()
            return response.status,json.loads(response.read())
        finally:
            con.close()

    with serving(server) as port:
        started=time.monotonic()
        code,body=post('status',{'subscription':sub,'agent':'SampleAgent'})
        assert code==200 and body['enabled'] is False
        code,body=post('save',{'subscription':sub,'agent':'SampleAgent',
                               'reply_needed':True,'finished':True,'previews':False})
        elapsed=time.monotonic()-started
        assert code==200 and body=={'enabled':True,'reply_needed':True,'finished':True,'previews':False}
        assert elapsed<1.0
        assert len(calls)==1


def test_single_flight_coalesces_concurrent_cold_roster_fetches(tmp_path):
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    entered,release=threading.Event(),threading.Event()
    calls=[]
    fail_mode=[False]

    def roster():
        calls.append(1)
        entered.set()
        assert release.wait(3)
        if fail_mode[0]:
            raise TimeoutError('slow_agents')
        return push.project_roster({
            'scope_mode':'instance','mail_instance_id':uuid_str,
            'agents':[{'name':'SampleAgent','mail_instance_id':uuid_str,'mail_agent_id':1,
                       'running':True,'act_state':'wait','retired':False,'created':1}],
        })

    service=push.PushService(
        tmp_path/'push','owner@example.test','https://phone.example.ts.net:9443',
        roster,lambda name:{'events':[]},lambda:{'on':False,'supported':True},
        enabled=True,sender=lambda *_:201,ready=lambda:True,
    )
    service.public_key()
    _,sub=recipient()
    results={}

    def run_call(target_service,key,op,payload):
        try:
            results[key]=('ok',target_service.call(op,payload))
        except push.PushError as exc:
            results[key]=('err',str(exc),exc.status)

    joined=threading.Event()
    service._on_roster_join=joined.set
    t1=threading.Thread(target=run_call,args=(service,'status','status',{'subscription':sub,'agent':'SampleAgent'}))
    t2=threading.Thread(target=run_call,args=(service,'save','save',{'subscription':sub,'agent':'SampleAgent',
                                                                      'reply_needed':True,'finished':True,'previews':False}))
    t1.start()
    try:
        assert entered.wait(2)
        t2.start()
        assert joined.wait(2)
        release.set()
        t1.join(3);t2.join(3)
    finally:
        release.set()
    assert len(calls)==1
    assert results['status'][0]=='ok' and results['save']==('ok',{'enabled':True,'reply_needed':True,'finished':True,'previews':False})

    # Concurrent cold failure also coalesces into one upstream attempt and both raise 503 roster_timeout.
    calls.clear();results.clear();entered.clear();release.clear();joined.clear();fail_mode[0]=True
    cold=push.PushService(
        tmp_path/'push2','owner@example.test','https://phone.example.ts.net:9443',
        roster,lambda name:{'events':[]},lambda:{'on':False,'supported':True},
        enabled=True,sender=lambda *_:201,ready=lambda:True,
    )
    cold.public_key()
    cold._on_roster_join=joined.set
    t3=threading.Thread(target=run_call,args=(cold,'status','status',{'subscription':sub,'agent':'SampleAgent'}))
    t4=threading.Thread(target=run_call,args=(cold,'save','save',{'subscription':sub,'agent':'SampleAgent',
                                                                   'reply_needed':True,'finished':True,'previews':False}))
    t3.start()
    try:
        assert entered.wait(2)
        t4.start()
        assert joined.wait(2)
        release.set()
        t3.join(3);t4.join(3)
    finally:
        release.set()
    assert len(calls)==1
    assert results['status']==('err','roster_timeout',503)
    assert results['save']==('err','roster_timeout',503)


def test_roster_cache_ttl_expiry_and_identity_uniqueness_preserved(tmp_path):
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    now=[100.0]
    roster_calls=[0]
    mode=['ok']
    rows=[
        {'name':'Alpha','mail_instance_id':uuid_str,'mail_agent_id':1,'running':True,'act_state':'wait','retired':False},
        {'name':'Beta','mail_instance_id':uuid_str,'mail_agent_id':2,'running':True,'act_state':'wait','retired':False},
        {'name':'Gamma','mail_instance_id':uuid_str,'mail_agent_id':3,'running':True,'act_state':'wait','retired':False},
    ]

    def fetch_roster():
        roster_calls[0]+=1
        if mode[0]=='timeout':
            raise TimeoutError('agents_timeout')
        if mode[0]=='oserror':
            raise ConnectionRefusedError('agents_down')
        return push.project_roster({'scope_mode':'instance','mail_instance_id':uuid_str,'agents':rows})

    service=push.PushService(
        tmp_path/'push','owner@example.test','https://phone.example.ts.net:9443',
        fetch_roster,lambda name:{'events':[]},lambda:{'on':False,'supported':True},
        enabled=True,sender=lambda *_:201,ready=lambda:True,clock=lambda:now[0],roster_ttl=20.0,
    )
    service.public_key()
    _,sub=recipient()

    assert service.call('status',{'subscription':sub,'agent':'Alpha'})['enabled'] is False
    assert roster_calls[0]==1

    # Within TTL: uses cached roster without calling roster() again.
    now[0]=115.0
    assert service.call('save',{'subscription':sub,'agent':'Beta',
                                'reply_needed':True,'finished':True,'previews':False})['finished'] is True
    assert roster_calls[0]==1

    # Mutate backend: Alpha retired, Beta collides with Broken, Gamma stays valid.
    rows[:]=[
        {'name':'Alpha','mail_instance_id':uuid_str,'mail_agent_id':1,'running':False,'act_state':'','retired':True},
        {'name':'Beta','mail_instance_id':uuid_str,'mail_agent_id':2,'running':True,'act_state':'wait','retired':False},
        {'name':'Broken','mail_instance_id':uuid_str,'mail_agent_id':2,'running':True,'act_state':'wait','retired':False},
        {'name':'Gamma','mail_instance_id':uuid_str,'mail_agent_id':3,'running':True,'act_state':'wait','retired':False},
    ]

    # Past TTL: refreshes and rejects newly retired and colliding rows with 409 agent_unavailable.
    now[0]=121.0
    with pytest.raises(push.PushError,match='agent_unavailable') as retired_exc:
        service.call('status',{'subscription':sub,'agent':'Alpha'})
    assert retired_exc.value.status==409
    assert roster_calls[0]==2
    with pytest.raises(push.PushError,match='agent_unavailable') as colliding_exc:
        service.call('save',{'subscription':sub,'agent':'Beta',
                             'reply_needed':True,'finished':False,'previews':False})
    assert colliding_exc.value.status==409
    assert roster_calls[0]==2
    assert service.call('status',{'subscription':sub,'agent':'Gamma'})['enabled'] is True
    assert roster_calls[0]==2

    # Backward clock jump invalidates the cache and refreshes.
    now[0]=50.0
    assert service.call('status',{'subscription':sub,'agent':'Gamma'})['enabled'] is True
    assert roster_calls[0]==3

    # After TTL expiry, never fall back to expired roster on TimeoutError or OSError.
    now[0]=75.0
    mode[0]='timeout'
    with pytest.raises(push.PushError,match='roster_timeout') as timeout_exc:
        service.call('status',{'subscription':sub,'agent':'Gamma'})
    assert timeout_exc.value.status==503
    assert roster_calls[0]==4

    mode[0]='oserror'
    with pytest.raises(push.PushError,match='roster_unavailable') as unavail_exc:
        service.call('save',{'subscription':sub,'agent':'Gamma',
                             'reply_needed':True,'finished':True,'previews':False})
    assert unavail_exc.value.status==503
    assert roster_calls[0]==5


def test_superseded_roster_fetch_never_overwrites_newer_publication_or_binds_stale_identity(tmp_path):
    inst_a='11111111-1111-4111-8111-111111111111'
    inst_b='22222222-2222-4222-8222-222222222222'
    hex_a=inst_a.replace('-','')
    hex_b=inst_b.replace('-','')
    now=[100.0]
    entered,release=threading.Event(),threading.Event()
    calls=[0]

    def slow_instance_a():
        calls[0]+=1
        entered.set()
        assert release.wait(3)
        return push.project_roster({
            'scope_mode':'instance','mail_instance_id':inst_a,
            'agents':[{'name':'Alpha','mail_instance_id':inst_a,'mail_agent_id':1,
                       'running':True,'act_state':'wait','retired':False}],
        })

    service=push.PushService(
        tmp_path/'push','owner@example.test','https://phone.example.ts.net:9443',
        slow_instance_a,lambda name:{'events':[]},lambda:{'on':False,'supported':True},
        enabled=True,sender=lambda *_:201,ready=lambda:True,clock=lambda:now[0],
    )
    service.public_key()
    _,sub=recipient()
    device_id=push.digest(sub['endpoint'])
    outcome={}

    def do_save():
        try:
            outcome['result']=service.call('save',{'subscription':sub,'agent':'Alpha',
                                                   'reply_needed':True,'finished':True,'previews':False})
        except push.PushError as exc:
            outcome['error']=(str(exc),exc.status)

    worker=threading.Thread(target=do_save)
    worker.start()
    try:
        assert entered.wait(2)
        # Newer Reader observation publishes Alpha under instance B while instance A fetch is still in flight.
        now[0]=102.0
        assert service.note_raw_roster({
            'scope_mode':'instance','mail_instance_id':inst_b,
            'agents':[{'name':'Alpha','mail_instance_id':inst_b,'mail_agent_id':99,
                       'running':True,'act_state':'wait','retired':False}],
        },observed_at=now[0]) is True
        # Advance clock before slow instance A finishes so completion time > B's timestamp.
        now[0]=104.0
        release.set()
        worker.join(3)
    finally:
        release.set()

    assert outcome['result']=={'enabled':True,'reply_needed':True,'finished':True,'previews':False}
    saved_agents=service.devices[device_id]['agents']
    assert push.digest([hex_b,99]) in saved_agents
    assert push.digest([hex_a,1]) not in saved_agents
    # Cache remains instance B (0 extra fetches).
    assert service.call('status',{'subscription':sub,'agent':'Alpha'})['finished'] is True
    assert calls[0]==1

    # Out-of-order external observation with older seq is also rejected.
    older_seq=service.begin_roster_observation()
    newer_seq=service.begin_roster_observation()
    assert service.note_raw_roster({
        'scope_mode':'instance','mail_instance_id':inst_b,
        'agents':[{'name':'Alpha','mail_instance_id':inst_b,'mail_agent_id':99,
                   'running':False,'act_state':'','retired':True}],
    },observed_at=now[0],seq=newer_seq) is True
    assert service.note_raw_roster({
        'scope_mode':'instance','mail_instance_id':inst_a,
        'agents':[{'name':'Alpha','mail_instance_id':inst_a,'mail_agent_id':1,
                   'running':True,'act_state':'wait','retired':False}],
    },observed_at=now[0]+1,seq=older_seq) is False
    with pytest.raises(push.PushError,match='agent_unavailable'):
        service.call('status',{'subscription':sub,'agent':'Alpha'})

    # If the newer publication retired Alpha while an older fetch was in flight, save must fail 409.
    entered.clear();release.clear();outcome.clear()
    now[0]=150.0
    worker2=threading.Thread(target=do_save)
    worker2.start()
    try:
        assert entered.wait(2)
        assert service.note_raw_roster({
            'scope_mode':'instance','mail_instance_id':inst_b,
            'agents':[{'name':'Alpha','mail_instance_id':inst_b,'mail_agent_id':99,
                       'running':False,'act_state':'','retired':True}],
        },observed_at=now[0]) is True
        release.set()
        worker2.join(3)
    finally:
        release.set()
    assert outcome['error']==('agent_unavailable',409)


def test_wall_clock_rollback_replaces_future_dated_cache_without_resurrection(tmp_path):
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    now=[100.0]
    calls=[0]
    fail=[False]
    rows=[{'name':'Alpha','mail_instance_id':uuid_str,'mail_agent_id':1,
           'running':True,'act_state':'wait','retired':False}]

    def fetch_roster():
        calls[0]+=1
        if fail[0]:
            raise TimeoutError('late')
        return push.project_roster({'scope_mode':'instance','mail_instance_id':uuid_str,'agents':rows})

    service=push.PushService(
        tmp_path/'push','owner@example.test','https://phone.example.ts.net:9443',
        fetch_roster,lambda name:{'events':[]},lambda:{'on':False,'supported':True},
        enabled=True,sender=lambda *_:201,ready=lambda:True,clock=lambda:now[0],roster_ttl=20.0,
    )
    service.public_key()
    _,sub=recipient()

    # Cache stamped at 100.0 with Alpha active.
    assert service.call('status',{'subscription':sub,'agent':'Alpha'})['enabled'] is False
    assert calls[0]==1

    # Wall clock rolls back to 95.0; backend retires Alpha and adds Beta.
    now[0]=95.0
    rows[:]=[
        {'name':'Alpha','mail_instance_id':uuid_str,'mail_agent_id':1,'running':False,'act_state':'','retired':True},
        {'name':'Beta','mail_instance_id':uuid_str,'mail_agent_id':2,'running':True,'act_state':'wait','retired':False},
    ]
    assert service.call('status',{'subscription':sub,'agent':'Beta'})['enabled'] is False
    assert calls[0]==2

    # When wall clock reaches 100.0 again, Alpha must stay retired (old rows never resurrect) with 0 extra fetches.
    now[0]=100.0
    with pytest.raises(push.PushError,match='agent_unavailable'):
        service.call('status',{'subscription':sub,'agent':'Alpha'})
    assert service.call('status',{'subscription':sub,'agent':'Beta'})['enabled'] is False
    assert calls[0]==2

    # Even if a refresh fails after a rollback, the cleared future-dated entry cannot resurrect at 100.0.
    now[0]=94.0
    fail[0]=True
    with pytest.raises(push.PushError,match='roster_timeout'):
        service.call('status',{'subscription':sub,'agent':'Beta'})
    now[0]=100.0
    with pytest.raises(push.PushError,match='roster_timeout'):
        service.call('status',{'subscription':sub,'agent':'Beta'})


def test_waiter_revalidates_completed_flight_when_superseded_before_consumption(tmp_path):
    inst_a='11111111-1111-4111-8111-111111111111'
    inst_b='22222222-2222-4222-8222-222222222222'
    hex_a=inst_a.replace('-','')
    hex_b=inst_b.replace('-','')
    now=[100.0]
    entered,release,joined=threading.Event(),threading.Event(),threading.Event()

    def fetch_instance_a():
        entered.set()
        assert release.wait(3)
        return push.project_roster({
            'scope_mode':'instance','mail_instance_id':inst_a,
            'agents':[{'name':'Alpha','mail_instance_id':inst_a,'mail_agent_id':1,
                       'running':True,'act_state':'wait','retired':False}],
        })

    service=push.PushService(
        tmp_path/'push','owner@example.test','https://phone.example.ts.net:9443',
        fetch_instance_a,lambda name:{'events':[]},lambda:{'on':False,'supported':True},
        enabled=True,sender=lambda *_:201,ready=lambda:True,clock=lambda:now[0],
    )
    service.public_key()
    _,sub=recipient()
    device_id=push.digest(sub['endpoint'])
    results={}

    def publish_b_before_consume():
        service._before_waiter_consume=None
        assert service.note_raw_roster({
            'scope_mode':'instance','mail_instance_id':inst_b,
            'agents':[{'name':'Alpha','mail_instance_id':inst_b,'mail_agent_id':99,
                       'running':True,'act_state':'wait','retired':False}],
        },observed_at=now[0]) is True

    service._on_roster_join=joined.set
    service._before_waiter_consume=publish_b_before_consume

    def run_leader():
        results['leader']=service.call('status',{'subscription':sub,'agent':'Alpha'})

    def run_waiter():
        results['waiter']=service.call('save',{'subscription':sub,'agent':'Alpha',
                                               'reply_needed':True,'finished':True,'previews':False})

    t_leader=threading.Thread(target=run_leader)
    t_waiter=threading.Thread(target=run_waiter)
    t_leader.start()
    try:
        assert entered.wait(2)
        t_waiter.start()
        assert joined.wait(2)
        release.set()
        t_leader.join(3);t_waiter.join(3)
    finally:
        release.set()

    assert results['waiter']=={'enabled':True,'reply_needed':True,'finished':True,'previews':False}
    saved_agents=service.devices[device_id]['agents']
    assert push.digest([hex_b,99]) in saved_agents
    assert push.digest([hex_a,1]) not in saved_agents

    # Same wakeup race when B retired Alpha: waiter must reject with 409 agent_unavailable.
    entered.clear();release.clear();joined.clear();results.clear()
    now[0]=150.0
    def publish_retired_b():
        service._before_waiter_consume=None
        assert service.note_raw_roster({
            'scope_mode':'instance','mail_instance_id':inst_b,
            'agents':[{'name':'Alpha','mail_instance_id':inst_b,'mail_agent_id':99,
                       'running':False,'act_state':'','retired':True}],
        },observed_at=now[0]) is True

    service._before_waiter_consume=publish_retired_b
    def run_waiter_retired():
        try:
            results['waiter']=('ok',service.call('save',{'subscription':sub,'agent':'Alpha',
                                                         'reply_needed':True,'finished':True,'previews':False}))
        except push.PushError as exc:
            results['waiter']=('err',str(exc),exc.status)

    t_leader2=threading.Thread(target=run_leader)
    t_waiter2=threading.Thread(target=run_waiter_retired)
    t_leader2.start()
    try:
        assert entered.wait(2)
        t_waiter2.start()
        assert joined.wait(2)
        release.set()
        t_leader2.join(3);t_waiter2.join(3)
    finally:
        release.set()
    assert results['waiter']==('err','agent_unavailable',409)


def test_active_observer_tick_joins_inflight_fetch_started_during_demo_check(tmp_path):
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    hex_str=uuid_str.replace('-','')
    now=[100.0]
    roster_calls=[0]
    demo_entered,demo_release=threading.Event(),threading.Event()
    roster_entered,roster_release=threading.Event(),threading.Event()
    tick_joined=threading.Event()
    pause_demo=[False]
    pause_roster=[False]

    def demo():
        if pause_demo[0]:
            pause_demo[0]=False
            demo_entered.set()
            assert demo_release.wait(3)
        return {'on':False,'supported':True}

    def roster():
        roster_calls[0]+=1
        if pause_roster[0]:
            roster_entered.set()
            assert roster_release.wait(3)
        return push.project_roster({
            'scope_mode':'instance','mail_instance_id':uuid_str,
            'agents':[{'name':'Alpha','mail_instance_id':uuid_str,'mail_agent_id':7,
                       'running':True,'act_state':'wait','retired':False,'created':1}],
        })

    service=push.PushService(
        tmp_path/'push','owner@example.test','https://phone.example.ts.net:9443',
        roster,lambda name:{'events':[]},demo,
        enabled=True,sender=lambda *_:201,ready=lambda:True,clock=lambda:now[0],
    )
    service.public_key()
    _,sub=recipient()
    service.call('save',{'subscription':sub,'agent':'Alpha',
                         'reply_needed':True,'finished':True,'previews':False})

    # Expire cache so both tick() and status see a cold cache.
    now[0]=100.0+push.ROSTER_CACHE_TTL+5
    base_now=now[0]
    roster_calls[0]=0
    pause_demo[0]=True
    pause_roster[0]=True
    service._on_roster_join=tick_joined.set
    results={}

    t_tick=threading.Thread(target=service.tick)
    t_status=threading.Thread(target=lambda:results.setdefault('status',service.call('status',{'subscription':sub,'agent':'Alpha'})))

    t_tick.start()
    try:
        # tick() started at observed=base_now and paused inside demo().
        assert demo_entered.wait(2)
        # Cold push fetch starts at base_now + 1 while tick() is still in demo().
        now[0]=base_now+1.0
        t_status.start()
        assert roster_entered.wait(2)
        # tick() reaches _fetch_roster at now = base_now + 2 and must join the flight started at base_now + 1.
        now[0]=base_now+2.0
        demo_release.set()
        assert tick_joined.wait(2)
        roster_release.set()
        t_tick.join(3);t_status.join(3)
    finally:
        demo_release.set();roster_release.set()

    assert roster_calls[0]==1
    assert results['status']=={'enabled':True,'reply_needed':True,'finished':True,'previews':False}
    assert push.digest([hex_str,7]) in service.previous


@pytest.mark.parametrize('jump,expected_code',[(31.0,'roster_timeout'),(-5.0,'roster_unavailable')])
def test_clock_rollback_and_forward_jump_during_cold_flight_fail_closed(tmp_path,jump,expected_code):
    uuid_str='4ae7652e-8db9-4382-888b-a2b966981be8'
    now=[100.0]
    entered,release,joined=threading.Event(),threading.Event(),threading.Event()

    def jumping_roster():
        entered.set()
        assert release.wait(3)
        now[0]+=jump
        return push.project_roster({
            'scope_mode':'instance','mail_instance_id':uuid_str,
            'agents':[{'name':'Alpha','mail_instance_id':uuid_str,'mail_agent_id':1,
                       'running':True,'act_state':'wait','retired':False}],
        })

    service=push.PushService(
        tmp_path/'push','owner@example.test','https://phone.example.ts.net:9443',
        jumping_roster,lambda name:{'events':[]},lambda:{'on':False,'supported':True},
        enabled=True,sender=lambda *_:201,ready=lambda:True,clock=lambda:now[0],
    )
    service.public_key()
    _,sub=recipient()
    service._on_roster_join=joined.set
    outcomes={}

    def run_call(label,op,payload):
        try:
            outcomes[label]=('ok',service.call(op,payload))
        except push.PushError as exc:
            outcomes[label]=('err',str(exc),exc.status)

    t1=threading.Thread(target=run_call,args=('save','save',{'subscription':sub,'agent':'Alpha',
                                                             'reply_needed':True,'finished':True,'previews':False}))
    t2=threading.Thread(target=run_call,args=('status','status',{'subscription':sub,'agent':'Alpha'}))
    t1.start()
    try:
        assert entered.wait(2)
        t2.start()
        assert joined.wait(2)
        release.set()
        t1.join(3);t2.join(3)
    finally:
        release.set()

    assert outcomes['save']==('err',expected_code,503)
    assert outcomes['status']==('err',expected_code,503)
    assert not service.devices
    assert service._roster_cache is None
