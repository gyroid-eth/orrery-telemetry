"""Agents on the other computers that wait for a person: one notification each, from the entry computer."""
import copy
import io
import json
import threading
import time
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from dashboard import mobile_push as push, mobile_relay, server
from test_mobile_push import env  # noqa: F401  Local receiver and private temp store.

INSTANCE='b'*32


def machine(act='work',*,slug='laptop',fresh=True,stickers=None,created=1,name='Remote'):
    return dict(slug=slug,fresh=fresh,mail_instance_id=INSTANCE if fresh else None,stickers=stickers,
                agents=[dict(name=name,id='7',created=created,act_state=act)] if fresh else [])


@pytest.fixture
def peers(env):  # noqa: F811
    env.page=[machine()];env.asked=[]
    def read():
        env.asked.append(env.state['now'])
        if isinstance(env.page,Exception):raise env.page
        return {'version':1,'machines':copy.deepcopy(env.page)}
    env.service.peers=read
    def pass_time(seconds=90):
        for _ in range(seconds//5):
            env.tick()
            if env.service.peer_thread:env.service.peer_thread.join(5)
    env.pass_time=pass_time
    env.sent=lambda:[p for _,p in env.state['calls']]
    pass_time()
    assert not env.sent()
    return env


@pytest.mark.parametrize('act,body',[('question','Question'),('ask','Approval requested')])
def test_question_and_approval_notify_once_without_their_words(peers,act,body):
    peers.save(previews=True)
    peers.page=[machine(act)];peers.pass_time(45)
    assert peers.sent()==[dict(title='Remote@laptop — Reply needed',body=body,agent='Remote',machine='laptop',kind='sticker',
                               tag=push.digest([push.digest([INSTANCE,7]),'reply'])[:32])]
    peers.pass_time(600);assert len(peers.sent())==1
    peers.page=[machine('work')];peers.pass_time();peers.page=[machine(act)];peers.pass_time()
    assert len(peers.sent())==2


def test_tag_equals_the_one_of_the_agents_own_computer(peers):
    """One receiver with both notifications shows one."""
    peers.page=[machine('question')];peers.pass_time()
    remote=peers.sent()[0]['tag']
    peers.agent.update(mail_instance_id=INSTANCE,mail_agent_id=7)
    peers.page=[machine('wait')];peers.tick('wait',2);peers.tick('question',3)
    assert [p['tag'] for p in peers.sent()]==[remote,remote]


@pytest.mark.parametrize('away',[dict(fresh=False),'error','gone'])
def test_a_computer_out_of_reach_is_not_an_answer(peers,away):
    peers.page=[machine('question')];peers.pass_time();assert len(peers.sent())==1
    peers.page=(OSError('down') if away=='error' else [] if away=='gone' else [machine(**away)])
    peers.pass_time(1800)
    peers.page=[machine('question')];peers.pass_time()
    assert len(peers.sent())==1
    peers.page=[machine('question',created=2)];peers.pass_time()  # Started anew, and asks again.
    assert len(peers.sent())==2


def test_an_agent_that_cannot_be_read_for_a_moment_does_not_ring_again(peers):
    peers.page=[machine('question')];peers.pass_time()
    peers.page=[machine('unknown')];peers.pass_time()
    peers.page=[dict(machine('question'),mail_instance_id=None)];peers.pass_time()  # Its identity was unreadable.
    peers.page=[machine('question')];peers.pass_time()
    assert len(peers.sent())==1


def test_an_ended_agent_is_forgotten(peers):
    peers.page=[machine('question')];peers.pass_time()
    peers.page=[dict(machine(),agents=[])];peers.pass_time()
    assert peers.service.peer_seen['laptop']['agents']=={}


def test_a_question_asked_while_out_of_reach_notifies_on_return(peers):
    peers.page=[machine(fresh=False)];peers.pass_time(600)
    peers.page=[machine('question')];peers.pass_time()
    assert len(peers.sent())==1


def test_out_of_reach_before_the_second_look_waits_and_does_not_hurry(peers):
    read,answers=peers.service.peers,[machine('question')]
    peers.service.peers=lambda:{'machines':[answers.pop()]} if answers else read()  # Seen once, and then it sleeps.
    peers.page=[machine(fresh=False)];peers.pass_time(60);assert not answers
    peers.asked.clear()
    peers.pass_time(300);assert len(peers.asked)<=10 and not peers.sent()
    peers.page=[machine('question')];peers.pass_time();assert len(peers.sent())==1


def test_what_waited_before_the_phone_asked_is_not_news(env):  # noqa: F811
    env.service.peers=lambda:{'version':1,'machines':[machine('question')]}
    for _ in range(30):
        env.tick()
        if env.service.peer_thread:env.service.peer_thread.join(5)
    assert not env.state['calls']


def test_sleeping_computer_does_not_delay_this_computers_notifications(peers):
    gate=threading.Event()
    peers.service.peers=lambda:gate.wait(20) and {'machines':[]}
    peers.tick(count=8)
    began=time.monotonic()
    peers.tick('question',4)
    assert time.monotonic()-began<2 and [p['title'] for p in peers.sent()]==['SampleAgent — Reply needed']
    assert sum(t.name=='mobile-push-peers' for t in threading.enumerate())==1
    gate.set()


def test_asks_every_half_minute_and_never_without_a_phone_that_wants_it(peers):
    peers.asked.clear();peers.pass_time(600)
    assert 19<=len(peers.asked)<=21
    peers.save(reply_needed=False);peers.pass_time(5);peers.asked.clear();peers.pass_time(300);assert not peers.asked
    peers.service.call('remove',{'subscription':peers.sub});peers.pass_time(300);assert not peers.asked


def test_demo_hides_the_words_of_the_name_and_still_delivers_the_route(peers):
    peers.service.demo=lambda:{'on':True,'supported':True,'words':['Remote'],'identity':{'hosts':['laptop']}}
    peers.page=[machine('question')];peers.pass_time()
    assert [(p['title'],p['agent'],p['machine']) for p in peers.sent()]==[('******@****** — Reply needed','Remote','laptop')]


def test_new_stickers_notify_once_and_a_failed_read_is_repeated(peers):
    stats=lambda revision,count:dict(revision=revision,count=count,origin_instance=INSTANCE)
    rows=lambda *keys:dict(status=200,origin_instance=INSTANCE,revision=max(r for _,r in keys),
                           items=[dict(key=k,revision=r) for k,r in keys])
    peers.page=[machine(stickers=stats(4,1))];peers.pass_time();assert not peers.sent()
    answers=[None,rows(('new',5),('old',4))]
    peers.service.peer_stickers=lambda slug:answers.pop(0) if len(answers)>1 else answers[0]
    peers.page=[machine(stickers=stats(5,2))];peers.pass_time(120)
    assert [(p['kind'],p['title'],p['body']) for p in peers.sent()]==[('sticker','ORRERY','Reply needed')]
    peers.page=[machine(fresh=False)];peers.pass_time(300)
    peers.page=[machine(stickers=stats(5,2))];peers.pass_time();assert len(peers.sent())==1
    peers.page=[machine(stickers=stats(6,1))];peers.pass_time();assert len(peers.sent())==1  # One was answered.


@pytest.mark.parametrize('damage',[dict(slug='bad slug'),dict(agents=[dict(name='x@y',id='1',act_state='question')]),
                                   dict(agents=[{}]),dict(agents=None)])
def test_a_damaged_answer_of_one_computer_leaves_the_others(peers,damage):
    peers.page=[dict(machine('wait',slug='other'),**damage),machine('question')];peers.pass_time()
    assert [p['machine'] for p in peers.sent()]==['laptop']


def result(agents,**over):
    return {'state':'connected','auth':'verified','directory_stale':False,'mail_instance_id':INSTANCE,
            'agents':agents,'stickers':None,**over}


@pytest.mark.parametrize('program',['claude-code','codex','antigravity','dsh','hermes'])
@pytest.mark.parametrize('act',['question','ask'])
def test_waiting_payload_has_every_harness_and_only_what_is_needed(monkeypatch,program,act):
    row=dict(name='Remote',id='7',program=program,running=True,act_state=act,created=3,cwd='/private',task='secret')
    monkeypatch.setattr(server,'_load_peer_snapshot_config',lambda:{'peers':{'Laptop':{}}})
    monkeypatch.setattr(server,'_fetch_peer_rosters',lambda cfg:{'Laptop':result([row,dict(row,name='Gone',running=False)])})
    assert server._peer_waiting_payload()=={'version':1,'machines':[dict(slug='laptop',fresh=True,mail_instance_id=INSTANCE,
        stickers=None,agents=[dict(name='Remote',id='7',created=3,act_state=act)])]}


def test_mail_only_peer_has_no_rows_and_never_notifies(peers,monkeypatch):
    """Through what a Mail only peer really sends."""
    from agentstack_mail.peer_mail import _mail_only_roster
    raw=dict(machine_label='laptop',roster_observed=True,stickers=dict(revision=9,count=1,origin_instance=INSTANCE),
             agents=[dict(id='7',name='Remote',program='codex',running=True,presence_observed=True,act_state='question')])
    shown=_mail_only_roster(raw)
    monkeypatch.setattr(server,'_load_peer_snapshot_config',lambda:{'peers':{'laptop':{}}})
    monkeypatch.setattr(server,'_fetch_peer_rosters',lambda cfg:{'laptop':result(shown['agents'],stickers=shown.get('stickers'))})
    assert server._peer_waiting_payload()['machines'][0]['agents']==[]
    peers.service.peers=server._peer_waiting_payload;peers.pass_time(300);assert not peers.sent()


@pytest.mark.parametrize('over',[dict(state='offline'),dict(directory_stale=True),dict(auth='failed')])
def test_old_rows_of_an_unreachable_computer_are_not_passed_on(monkeypatch,over):
    row=dict(name='Remote',id='7',running=True,act_state='question')
    monkeypatch.setattr(server,'_load_peer_snapshot_config',lambda:{'peers':{'laptop':{}}})
    monkeypatch.setattr(server,'_fetch_peer_rosters',lambda cfg:{'laptop':result([row],**over)})
    assert server._peer_waiting_payload()['machines']==[dict(slug='laptop',fresh=False,agents=[])]


def test_no_peers_is_an_empty_answer(monkeypatch):
    monkeypatch.setattr(server,'_load_peer_snapshot_config',lambda:None)
    assert json.dumps(server._peer_waiting_payload())=='{"version": 1, "machines": []}'


def test_a_damaged_answer_does_not_forget_what_was_told(peers):
    peers.page=[machine('question')];peers.pass_time()
    peers.page=[dict(machine(),agents=[{}])];peers.pass_time()
    peers.page=[machine('question')];peers.pass_time();assert len(peers.sent())==1


def test_relay_reads_the_dashboards_answer(monkeypatch):
    row=dict(name='Remote',id='7',running=True,act_state='ask',created=1)
    monkeypatch.setattr(server,'_load_peer_snapshot_config',lambda:{'peers':{'laptop':{}}})
    monkeypatch.setattr(server,'_fetch_peer_rosters',lambda cfg:{'laptop':result([row])})
    httpd=ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
    threading.Thread(target=httpd.serve_forever,daemon=True).start()
    try:assert mobile_relay.Upstream(httpd.server_port).peer_waiting()==server._peer_waiting_payload()
    finally:httpd.shutdown();httpd.server_close()


def test_the_question_after_an_answer_from_this_phone_notifies_too(peers):
    peers.page=[machine('ask')];peers.pass_time();assert len(peers.sent())==1
    peers.service.peer_answered=peers.state['now']
    peers.pass_time(10);assert len(peers.sent())==1  # The answer is still on its way: the same question.
    peers.page=[machine('work')];peers.pass_time(5)
    peers.page=[machine('ask')];peers.pass_time(30);assert len(peers.sent())==2
    peers.asked.clear();peers.pass_time(300);assert len(peers.asked)<=12 and len(peers.sent())==2


@pytest.mark.parametrize('path,status,noted',[('/view/terminal/keys',200,True),('/view/terminal/commit',200,True),
                                              ('/view/terminal/keys',403,False),('/view/terminal/preview',200,False)])
def test_relay_notes_an_answer_that_the_other_computer_took(path,status,noted):
    service=SimpleNamespace(clock=lambda:50,peer_answered=None)
    upstream=SimpleNamespace(peer_relay=lambda *a,**k:(status,'application/json',b'{}',[],None))
    handler=SimpleNamespace(server=SimpleNamespace(mobile_push=service,mobile_upstream=upstream),wfile=io.BytesIO(),
                            _peer_relay_headers=lambda *a:{},_send_headers=lambda *a,**k:None)
    mobile_relay.Handler._peer_relay_forward(handler,'POST','laptop',path,path,b'{}')
    assert (service.peer_answered==50)==noted


def test_peer_finished_only_and_legacy_destination(peers):
    import re
    peers.save(agent='Remote@laptop', reply_needed=False)
    peers.page=[machine('wait')]
    peers.pass_time(120)
    payload, = peers.sent()
    assert payload['title'] == 'Remote@laptop — Work finished'
    assert payload['machine'] == 'laptop' and payload['agent'] == 'Remote'
    assert re.fullmatch('[a-f0-9]{32}', payload['tag'])
    assert payload['tag'] == push.digest([push.digest([INSTANCE,7]),'finished'])[:32]
    place = '#stickers' if payload.get('kind') == 'sticker' else '#notify=' + payload['agent']
    assert re.fullmatch('#stickers|#notify=[A-Za-z][A-Za-z0-9_-]{0,95}', place)
    assert place == '#stickers'


def test_no_completion_after_disconnect_or_reassignment(peers):
    peers.save(agent='Remote@laptop')
    peers.page=[machine(fresh=False)]
    peers.pass_time()
    peers.page=[machine('wait')]
    peers.pass_time()
    peers.page=[machine('work')]
    peers.pass_time()
    peers.page=[machine('wait', created=2)]
    peers.pass_time()
    assert not peers.sent()


def test_peer_mail_only_cannot_subscribe(peers):
    peers.page=[dict(machine(), agents=[])]
    with pytest.raises(push.PushError):
        peers.save(agent='Remote@laptop')


def test_brief_pause_is_not_finished(peers):
    peers.save(agent='Remote@laptop', reply_needed=False)
    peers.service._observe_peer(machine('wait'))
    peers.service._observe_peer(machine('work'))
    assert not peers.service.peer_pending


def test_reply_and_sticker_tags_are_independent(peers):
    peers.page=[machine('question')]
    peers.pass_time()
    tag = peers.sent()[0]['tag']
    sticker_key = push.digest(['sticker', INSTANCE, '7'])
    assert tag != push.digest([sticker_key, 'sticker'])[:32]
    assert tag != push.digest([push.digest([INSTANCE,7]), 'finished'])[:32]


def test_peer_never_quotes_a_previous_turn(peers):
    peers.service.peer_history = lambda *_: {'events': [
        dict(kind='text', role='assistant', id='old', text='Previous answer')]}
    peers.save(agent='Remote@laptop', previews=True)
    peers.page = [machine('wait')]
    peers.pass_time()
    assert [p['body'] for p in peers.sent()] == ['Work finished']


def test_peer_backlog_cannot_spend_local_budget(peers):
    service = peers.service
    peers.tick('question')
    service.peer_thread.join(2)
    service.peer_due = peers.state['now'] + 30
    for i in range(5):
        key = push.digest(['peer', i])
        service._event({'name': 'Other', '_push_id': key}, 'reply', i, '', 'question', machine='other')
        service.peer_seen['laptop']['agents'][str(i)] = dict(key=key, act='question')
    peers.tick()
    assert peers.sent()[0]['agent'] == 'SampleAgent'


@pytest.mark.parametrize('reset', ['remove', 'disable', 'reset', 'late'])
def test_discard_inflight_roster(peers, reset):
    started, release = threading.Event(), threading.Event()
    service = peers.service
    def read():
        started.set()
        release.wait(5)
        return {'machines': [machine('question')]}
    service.peers = read
    service.peer_due = 0
    peers.tick()
    assert started.wait(2)
    try:
        if reset == 'remove':
            service.call('remove', {'subscription': peers.sub})
            peers.save()
        elif reset == 'disable':
            peers.save(reply_needed=False)
            peers.save()
        elif reset == 'reset':
            service._reset()
        else:
            peers.state['now'] += 31
    finally:
        release.set()
        service.peer_thread.join(3)
    assert not any(a['act'] == 'question' for m in service.peer_seen.values() for a in m['agents'].values())


def test_local_instance_cannot_appear_twice(monkeypatch):
    monkeypatch.setattr(server, '_roster_scope', lambda: {'mail_instance_id': INSTANCE})
    monkeypatch.setattr(server, '_load_peer_snapshot_config', lambda: {'peers': {'peer': {}}})
    monkeypatch.setattr(server, '_fetch_peer_rosters', lambda _: {'peer': result([])})
    assert server._peer_waiting_payload()['machines'][0]['mail_instance_id'] is None


def test_demo_masks_unlisted_peer_slug(peers):
    peers.state['demo'] = True
    peers.page = [machine('question')]
    peers.pass_time()
    payload, = peers.sent()
    assert 'laptop' not in payload['title'] and payload['machine'] == 'laptop'


def test_completion_without_tmux_creation_time(peers):
    peers.page = [machine('work', created=None)]
    peers.pass_time()
    peers.save(agent='Remote@laptop', reply_needed=False)
    peers.page = [machine('wait', created=None)]
    peers.pass_time()
    assert len(peers.sent()) == 1


def test_slow_peer_publication_never_blocks_local_question(peers):
    started, release = threading.Event(), threading.Event()
    service, send = peers.service, peers.service.sender
    def delayed(sub, payload, *args):
        if payload.get('machine'):
            started.set()
            release.wait(5)
        return send(sub, payload, *args)
    service.sender = delayed
    peers.page = [machine('question')]
    service.peer_due = 0
    peers.pass_time(5)
    try:
        peers.tick()
        assert started.wait(2)
        peers.tick('question', 2)
        assert [p['agent'] for p in peers.sent()] == ['SampleAgent']
    finally:
        release.set()
        service.peer_thread.join(3)
    assert [p['agent'] for p in peers.sent()] == ['SampleAgent', 'Remote']


def test_local_completion_without_tmux_creation_time(env):
    env.agent.update(terminal=False, lifecycle='persistent')
    env.tick('work', 2)
    env.state['events'].append(dict(kind='text', role='assistant', id='new', text='Done'))
    env.tick('wait', 2)
    assert env.state['calls'][0][1]['title'] == 'SampleAgent — Work finished'


def test_remote_model_only_for_matching_phone_receipt(peers, monkeypatch):
    peers.save(reply_needed=False,finished=False)
    settings={'peers':{'Laptop':{'mail_only':True}}}
    receipt=dict(ticket='a'*32,message='Loaded · verified',phase='done')
    monkeypatch.setattr(server,'_load_peer_snapshot_config',lambda:settings)
    monkeypatch.setattr(server,'_fetch_peer_rosters',
                        lambda cfg:{'Laptop':result([],model_inventory=True,model_results=[receipt])})
    peers.service.peers=server._peer_waiting_payload
    peers.service.track_model('Laptop',receipt['ticket'])
    peers.pass_time(45)
    assert not peers.sent()
    settings['peers']['Laptop']['mail_only']=False
    peers.pass_time(45)
    assert len(peers.sent())==1 and peers.sent()[0]['body']=='Loaded · verified'
    peers.pass_time(90)
    assert len(peers.sent())==1 and not peers.service.model_jobs
