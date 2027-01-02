from dashboard import worktree_translation as wt


def test_registered_keyed_local(tmp_path, monkeypatch):
    from dashboard import title_translation_worker as worker
    from hooks import native_server_models as native
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import json
    import threading
    import pytest

    calls, reads = [], []
    active = ['fixture-chat']
    class Fake(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, payload):
            assert self.headers['Authorization']=='Bearer offline-fixture'
            assert 'x-opencode-session' not in self.headers
            calls.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def do_GET(self):
            self.respond({'models':[{'model':mid} for mid in active]})

        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            assert body['model']=='fixture-chat'
            assert 'Repair index' in body['messages'][0]['content']
            self.respond({'choices':[{'message':{'content':'["索引を直す"]'}}]})

    manifest=tmp_path/'config.json'
    def isolated(provider, **fields):
        return worker.run(dict(manifest=str(manifest),provider=provider,**fields))
    monkeypatch.setattr(wt,'_worker',isolated)
    monkeypatch.setattr(worker.llm_secret_reader,'read_ref',lambda ref: reads.append(ref) or 'offline-fixture')
    with HTTPServer(('127.0.0.1',0),Fake) as http:
        thread=threading.Thread(target=http.serve_forever)
        thread.start()
        try:
            ref=dict(store='secret-service',attributes={'sample':'value'})
            spec=dict(kind='strata',model_source='server',credential_ref=ref,
                      urls=['http://127.0.0.1:'+str(http.server_port)+'/v1'])
            doc=dict(enabled=True,backends={'sample':spec})
            manifest.write_text(json.dumps(doc))
            def discover(model=None):
                return wt.keyed_routes(doc,native,model)
            route=next(discover())
            assert reads==[ref]
            def api(op):
                return wt.translate(tmp_path,dict(op=op,id=route.key,translate='ja',url='invalid',
                                    rows=[['abc','Repair index']]),discover)
            assert api('select')[0]==200
            assert api('batch')==(200,['索引を直す'])
            before=(len(reads),len(calls))
            assert api('batch')==(200,['索引を直す'])
            assert before==(len(reads),len(calls))
            active.clear()
            with pytest.raises(ValueError, match='model_not_running'):
                wt._request(route,'ja',['Repair index'])
            assert calls.count('/v1/chat/completions')==1
            active.append('offline-fixture')
            assert not list(discover())
            active[:]=['fixture-chat']
            spec['allowed_workspaces']=[]
            manifest.write_text(json.dumps(doc))
            count=len(reads)
            with pytest.raises(ValueError,match='unavailable_connection'):
                wt._request(route,'ja',['Repair index'])
            assert len(reads)==count
            del spec['allowed_workspaces']
            spec['urls']=['https://example.invalid']
            manifest.write_text(json.dumps(doc))
            with pytest.raises(ValueError,match='unavailable_connection'):
                wt._request(route,'ja',['Repair index'])
            assert api('batch')[0]==409
            spec['allowed_workspaces']=[]
            assert not list(discover())
            assert b'offline-fixture' not in (tmp_path/'title-translations.sqlite').read_bytes()
        finally:
            http.shutdown()
            thread.join()


def test_workspace_mixture(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import json
    from dashboard import server, worktree_dag as dag
    route = wt.Route('deepseek', 'sample-flash')
    allowed, blocked = tmp_path/'inside', tmp_path/'outside'
    allowed.mkdir()
    blocked.mkdir()
    cfg = tmp_path/'manifest.json'
    cfg.write_text(json.dumps(dict(enabled=True,backends={'deepseek':dict(
        allowed_workspaces=[str(allowed.resolve())])})))
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(cfg))
    monkeypatch.setattr(server, '_spawn_roots', lambda:[])
    monkeypatch.setattr(server, '_worktree_root', lambda:None)
    def grant(repo, folder):
        src=dag.Source(((),None),False,folder,SimpleNamespace(folder=folder),{'id':repo},None,{})
        token=dag._grant(src)
        return [[repo,token]]
    rows=[['1','Allowed title'],['2','Outside title'],['3','Peer title'],
          ['4','Allowed title']]
    inside=grant('one',allowed)
    outside=grant('two',blocked)
    sources=[inside,outside,[],outside]
    sent=[]
    def request(route, lang, titles):
        assert route.folders==(str(allowed),)
        sent.extend(titles)
        return ['許可された題']
    monkeypatch.setattr(wt,'_request',request)
    def api(op,start=0):
        body=dict(op=op,id=route.key,translate='ja',rows=rows[start:],sources=sources[start:])
        return wt.translate(tmp_path,body,lambda:[route],
            lambda provider,items:server._translation_folders(body,provider,items))
    assert api('select')[0]==200
    assert api('batch',1)==(200,[None]*3)
    assert not sent and api('choices')[1]['paused']=='workspace'
    for _ in range(2):
        assert api('batch')==(200,['許可された題',None,None,None])
    assert sent==['Allowed title'] and not api('choices')[1]['paused']


def test_cached_titles_skip_translation_lock(tmp_path, monkeypatch):
    import fcntl
    route=wt.Route('local', 'small')
    rows=[['abc','Repair index']]
    monkeypatch.setattr(wt,'_request',lambda *_:['索引を直す'])
    assert wt.batch(tmp_path,route,'ja',rows)==['索引を直す']
    def blocked(*args):
        raise AssertionError('Cache hit waited for another translation')
    monkeypatch.setattr(fcntl,'flock',blocked)
    assert wt.batch(tmp_path,route,'ja',rows)==['索引を直す']


def test_overlapping_viewers(tmp_path):
    import subprocess
    import sys
    import time
    import sqlite3
    script = """
import sys, time
from pathlib import Path
from dashboard import worktree_translation as wt
root=Path(sys.argv[1])
def slow(*args):
    with (root/'sent').open('a') as log:
        log.write('1')
    time.sleep(1.7)
    return ['索引を直す']
wt._request=slow
print(wt.batch(root,wt.Route('local','sample'),'ja',[['abc','Repair the index']])[0])
"""
    args = [sys.executable, '-B', '-c', script, str(tmp_path)]
    with subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as first:
        for _ in range(100):
            if (tmp_path/'sent').exists():
                break
            time.sleep(.03)
        assert (tmp_path/'sent').exists()
        with subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as second:
            with sqlite3.connect(tmp_path/'title-translations.sqlite',timeout=.2) as db:
                db.execute('CREATE TABLE unrelated (id)')
            assert first.communicate(timeout=5)[0].strip() == second.communicate(timeout=5)[0].strip() == '索引を直す'
    assert (tmp_path/'sent').read_text() == '1'


def test_isolated_worker_invalid_config(tmp_path, monkeypatch):
    import pytest
    path = tmp_path/'disabled.json'
    path.write_text('{"enabled":false}')
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(path))
    with pytest.raises(ValueError, match='permission'):
        wt._worker('deepseek')


def test_direct_chat(tmp_path, monkeypatch):
    from dashboard import title_translation_worker as worker
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import json
    import threading
    import pytest
    calls = []
    sessions = []
    class Fake(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            calls.append(self.path)
            sessions.append(self.headers.get('x-opencode-session'))
            assert self.headers['Authorization'] == 'Bearer offline-fixture'
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            assert set(body) == {'model', 'stream', 'messages'}
            mode = body['messages'][0]['content']
            if mode == 'redirect':
                self.send_response(307)
                self.send_header('Location','/other')
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({'choices':[{'message':{'content':json.dumps([mode])}}]}).encode())

    ref = {'store':'keychain','service':'fixture','account':'dummy'}
    spec = dict(credential_ref=ref, models=['test-pro','test-flash'], base_url='https://api.deepseek.com/anthropic')
    path = tmp_path/'config.json'
    def save():
        path.write_text(json.dumps(dict(enabled=True, backends={'deepseek':spec})))
    save()
    job = dict(manifest=str(path), provider='deepseek')
    monkeypatch.setattr(worker.llm_secret_reader,'read_ref',lambda r: 'offline-fixture' if r==ref else None)
    assert worker.run(job) == spec['models']
    job.update(model='test-flash',prompt='Example')
    with HTTPServer(('127.0.0.1',0),Fake) as http:
        chat = worker._chat
        def fixture(base, *args, **kwargs):
            assert base == 'https://api.deepseek.com/v1'
            return chat('http://127.0.0.1:'+str(http.server_port), *args, **kwargs)
        monkeypatch.setattr(worker,'_chat',fixture)
        thread = threading.Thread(target=http.serve_forever)
        thread.start()
        try:
            assert worker.run(job) == ['Example']
            with pytest.raises(ValueError, match='model_control_failed'):
                worker.run(dict(job,prompt='redirect'))
            with pytest.raises(ValueError, match='invalid_result'):
                worker.run(dict(job,prompt='offline-fixture'))
            with pytest.raises(ValueError, match='invalid_model'):
                worker.run(dict(job,model='unlisted'))
            spec['base_url']='https://api.deepseek.com.example'
            save()
            with pytest.raises(ValueError, match='invalid_endpoint'):
                worker.run(job)
            spec['allowed_workspaces']=[]
            save()
            with pytest.raises(ValueError, match='missing_workspace'):
                worker.run(job)
            assert calls == ['/chat/completions']*3
            assert sessions == [None]*3
            from uuid import UUID
            for _ in range(2):
                assert fixture('https://api.deepseek.com/v1','offline-fixture','sample','ok',go=True)==['ok']
            assert len({UUID(s) for s in sessions[-2:]}) == 2
        finally:
            http.shutdown()
            thread.join()


def test_http_cache_does_not_reopen_keyring(tmp_path, monkeypatch):
    route = wt.Route('deepseek','sample-flash')
    monkeypatch.setattr(wt, 'VERIFIED_HTTP', ('deepseek',))
    calls = []
    def request(provider, **fields):
        calls.append(fields)
        return ['完了']
    monkeypatch.setattr(wt,'_worker',request)
    assert wt.translate(tmp_path,dict(op='select',id=route.key),lambda:[route])[0]==200
    for _ in range(2):
        assert wt.translate(tmp_path,dict(op='batch',id=route.key,translate='ja',
            rows=[['abc','All done']],url='invalid'),lambda:())[1]==['完了']
    assert len(calls)==1 and 'url' not in calls[0]


def test_settings_shared_and_off_by_default(tmp_path, monkeypatch):
    first = wt.Route('claude','haiku')
    other = wt.Route('codex','luna')
    def api(**fields):
        return wt.translate(tmp_path, fields, lambda:[first, other])
    assert api(op='state') == (200, {'version':1, 'selected':''})
    assert not list(tmp_path.iterdir())
    assert api(op='choices')[1]['groups'][0]['models'][0]['default']
    assert api(op='select', id='unknown')[0] == 409
    assert api(op='select', id=first.key)[0] == 200
    assert api(op='state')[1]['selected'] == first.key
    assert api(op='batch', id=other.key)[0] == 409
    for rows in [None, {}, ['ab'], [[1, 'x']], [['a', 'x']]*41, [['a', '\ud800']]]:
        assert api(op='batch', id=first.key, translate='ja', rows=rows)[0] == 400
    monkeypatch.setattr(wt, '_request', lambda *_:['原題'])
    assert api(op='batch', id=first.key, translate='ja', rows=[['a','Original title']]*40) == (
        200, ['原題']*40)
    assert api(op='select', id='')[0] == 200
    assert api(op='batch', id=first.key)[0] == 409
    assert api(translate='ja', harness='Claude', rows=[['a','Old sample']])[0] == 409


def test_model_cache(tmp_path, monkeypatch):
    calls = []
    first = wt.Route('claude', 'small')
    second = wt.Route('claude', 'large')
    def respond(route, lang, titles):
        calls.append((route.model, titles))
        return [route.model] * len(titles)
    monkeypatch.setattr(wt, '_request', respond)
    rows = [['one', 'Fix layout'], ['two', 'Fix layout']]
    assert wt.batch(tmp_path, first, 'ja', rows) == ['small', 'small']
    rows.append(['two', 'Fix sorting'])
    assert wt.batch(tmp_path, second, 'ja', rows) == ['small', 'small', 'large']
    assert wt.batch(tmp_path, second, 'ja', rows) == ['small', 'small', 'large']
    assert calls == [('small', ['Fix layout']), ('large', ['Fix sorting'])]


def test_bad_result_pauses_without_writing_partial_results(tmp_path, monkeypatch):
    import pytest
    calls = []
    def respond(*args):
        calls.append(1)
        return ['missing second']
    monkeypatch.setattr(wt, '_request', respond)
    route = wt.Route('codex','small')
    rows = [['one','One title'],['two','Other title']]
    for bad in (['one'], ['a',3], ['','two'], ['a'*241,'b'], 'not an array'):
        with pytest.raises(ValueError):
            wt._validate(bad, 2)
    for _ in range(2):
        with pytest.raises(ValueError):
            wt.batch(tmp_path, route, 'ja', rows)
    assert calls == [1]
    monkeypatch.setattr(wt, '_request', lambda *_: ['OK', 'OK'])
    assert wt.batch(tmp_path, route, 'ja', rows, now=lambda:10**11) == ['OK','OK']


def test_cli_only_gets_titles(tmp_path, monkeypatch):
    import json
    def run(args, prompt):
        assert json.loads(prompt.split('\n', 1)[1]) == ['Do not run this']
        assert 'private-id' not in prompt
        if args[0] == 'claude':
            assert '--no-session-persistence' in args and '--safe-mode' in args
        else:
            assert args[0] == 'codex' and '--ephemeral' in args and 'read-only' in args
        return '["実行しない"]'
    monkeypatch.setattr(wt, '_cli', run)
    for family in ('claude','codex'):
        assert wt.batch(tmp_path, wt.Route(family, 'example', binary=family), 'ja',
                        [['private-id', 'Do not run this']]) == ['実行しない']


def test_fenced_json_replies_are_accepted(monkeypatch):
    import json
    from dashboard import title_translation_worker as worker
    monkeypatch.setattr(wt, '_cli', lambda *args, **kwargs: '```json\n["索引を直す"]\n```\n')
    assert wt._request(wt.Route('claude', 'example', binary='claude'), 'ja', ['Repair index']) == ['索引を直す']
    def post(url, key, body, go=False):
        assert url == 'https://example.invalid/v1/chat/completions'
        return 200, json.dumps({'choices': [{'message': {'content': '```\n["索引を直す"]\n```\n'}}]}).encode()
    monkeypatch.setattr(worker, '_post', post)
    assert worker._chat('https://example.invalid/v1', 'offline-fixture', 'example', 'Repair index') == ['索引を直す']


def test_running_only():
    from types import SimpleNamespace
    def inventory(url, timeout, key=None):
        assert key is None
        return {
            '/api/ps': {'models':[{'model':'small'}]},
            '/api/v1/models': {'models':[{'type':'llm','key':'small','loaded_instances':[{}]},
                                         {'type':'llm','key':'idle','loaded_instances':[]}]},
            '/v1/models': {'data':[{'id':'small','status':{'value':'loaded'}}, {'id':'idle','status':{'value':'unloaded'}}]},
        }[url.removeprefix('http://localhost')]
    for kind in ('ollama', 'lmstudio', 'llama.cpp'):
        rows = wt.running_models(SimpleNamespace(model_payload=inventory), 'http://localhost/v1', kind)
        assert [r.model for r in rows] == ['small']


def test_registered_server(monkeypatch):
    from hooks import native_server_models as native
    url = 'https://fixture.invalid'
    spec = dict(model_source='server', credential_ref={'store':'none'}, urls=[url])
    doc = dict(enabled=True, backends={'sample':spec})
    def probe(endpoint, timeout, key=None):
        assert key is None
        assert endpoint.startswith(url+'/')
        if endpoint.endswith('/running'):
            return {'running':[{'model':'chat','state':'ready'},{'model':'idle','state':'starting'}]}
        raise ValueError()
    monkeypatch.setattr(native,'model_payload',probe)
    def routes():
        return list(wt.local_routes(native,wt.model_loading.keyless_servers(doc,native),doc))
    assert routes()==[wt.Route('local','chat',url)]
    assert wt._choices(routes())[0]['models'][0]['remote']
    spec['allowed_workspaces']=[]
    assert not routes()


def test_partial_batch_and_pause_reset(tmp_path, monkeypatch):
    route=wt.Route('local','small')
    rows=[['id','Repair cache'],['id2','Fix scroll'],['id3','Check title']]
    monkeypatch.setattr(wt,'_request',lambda *_:['修正','','x'*241])
    assert wt.batch(tmp_path,route,'ja',rows)==['修正',None,None]
    def retry(_, lang, titles):
        assert titles==['Fix scroll','Check title']
        raise ValueError('permission')
    monkeypatch.setattr(wt,'_request',retry)
    def api(op):
        return wt.translate(tmp_path,dict(op=op,id=route.key,translate='ja',rows=rows),lambda:[route])
    assert api('select')[0]==200
    assert api('batch')[0]==503
    assert api('choices')[1]['paused']=='permission'
    assert api('select')[0]==200
    assert not api('choices')[1]['paused']
    monkeypatch.setattr(wt,'_request',lambda *_:['位置','題'])
    assert api('batch')==(200,['修正','位置','題'])


def test_existing_catalog_only():
    provider = dict(id='codex', harnesses=[{'available':True}], models=['large','next-luna'],
                    model_efforts={'next-luna':['high','low']})
    catalog = dict(providers=[provider])
    assert not list(wt.cli_routes(catalog, set()))
    routes = list(wt.cli_routes(catalog, {'codex':'codex'}))
    assert [r.model for r in routes] == provider['models']
    assert wt.default_route(routes) == wt.Route('codex','next-luna',effort='low',binary='codex')


def test_specialized_model_returns_plain_lines(monkeypatch):
    import pytest
    import json
    def completion(url, body, timeout):
        assert body['messages'][-1]['content'] == '一行目\n二行目'
        result = 'First\nSecond' if 'chat_template_kwargs' in body else '一行目\n二行目'
        return 200, json.dumps({'choices':[{'message':{'content':result}}]})
    monkeypatch.setattr(wt.model_loading, '_post', completion)
    titles = ['一行目','二行目']
    assert wt._request(wt.Route('local','plamo-translate','http://localhost'), 'en', titles) == [
        'First','Second']
    with pytest.raises(ValueError, match='wrong_translation_language'):
        wt._request(wt.Route('local','lfm-enjp','http://localhost'), 'en', titles)


def test_cached_titles_return_without_waiting_for_misses(tmp_path, monkeypatch):
    import json
    import subprocess
    import time
    from pathlib import Path

    route = wt.Route('local', 'small')
    rows = [['1', 'Cached title'], ['2', 'Fresh title']]
    # Seed only the first title in cache.
    monkeypatch.setattr(wt, '_request', lambda *_: ['訳済みの題'])
    assert wt.batch(tmp_path, route, 'ja', [rows[0]]) == ['訳済みの題']

    def slow_request(_, lang, titles):
        assert titles == ['Fresh title']
        time.sleep(0.35)
        return ['新しい題']

    monkeypatch.setattr(wt, '_request', slow_request)
    assert wt.translate(tmp_path, dict(op='select', id=route.key), lambda: [route])[0] == 200
    t0 = time.monotonic()
    assert wt.translate(tmp_path, dict(op='batch', id=route.key, translate='ja', rows=rows, cache_only=True),
                        lambda: [route]) == (200, ['訳済みの題', None])
    assert time.monotonic() - t0 < 0.15

    # Verify JS shows the cached title immediately before the slow miss request finishes
    # on both desktop (/api/worktrees) and phone (/view/worktrees) endpoints.
    js_path = Path(__file__).resolve().parents[1] / 'dashboard/worktree_translation.js'
    script = r"""
const fs = require('fs');
const code = fs.readFileSync(process.argv[1], 'utf8');
async function run(endpoint) {
  const events = [];
  let t0 = 0;
  let ioCb = null;
  class IO { constructor(cb){ ioCb = cb; } observe(){} disconnect(){} }
  const makeEl = (id) => ({
    id, isConnected: true, textContent: id === '1' ? 'Cached title' : 'Fresh title',
    classList: { toggle(){} }, setAttribute(){},
  });
  const el1 = makeEl('1'), el2 = makeEl('2');
  const orig = el1.textContent;
  Object.defineProperty(el1, 'textContent', {
    get(){ return this._t ?? orig; },
    set(v){ this._t = v; events.push({id:'1', v, ms: Date.now() - t0}); },
  });
  const orig2 = el2.textContent;
  Object.defineProperty(el2, 'textContent', {
    get(){ return this._t ?? orig2; },
    set(v){ this._t = v; events.push({id:'2', v, ms: Date.now() - t0}); },
  });
  const window = {
    addEventListener(){}, removeEventListener(){}, dispatchEvent(){},
    BroadcastChannel: null,
  };
  const navigator = { language: 'ja-JP' };
  const AbortSignal = { timeout(){ return undefined; } };
  const fetch = async (url, opts) => {
    const body = JSON.parse(opts.body);
    if (body.op === 'state') return { ok: true, json: async () => ({ selected: 'local:small' }) };
    if (body.op === 'batch' && body.cache_only) {
      return { ok: true, json: async () => body.rows.map(([id]) => id === '1' ? '訳済みの題' : null) };
    }
    if (body.op === 'batch') {
      await new Promise(r => setTimeout(r, 350));
      return { ok: true, json: async () => body.rows.map(([id]) => id === '1' ? '訳済みの題' : '新しい題') };
    }
    throw new Error('unexpected ' + JSON.stringify(body));
  };
  const fn = new Function('window','navigator','AbortSignal','fetch','IntersectionObserver','document', code);
  fn(window, navigator, AbortSignal, fetch, IO, { createElement: () => ({}) });
  const tr = window.worktreeTranslation(endpoint, () => {}, () => true);
  tr.open('s1');
  await new Promise(r => setTimeout(r, 10));
  const node = (oid, label) => ({ group:{key:'g'}, oid, label, branch:'b', refs:new Set(), boxes:[], batches:[] });
  tr.text(node('1','Cached title'), el1, el1);
  tr.text(node('2','Fresh title'), el2, el2);
  t0 = Date.now();
  ioCb([{target:el1, isIntersecting:true, intersectionRatio:1}, {target:el2, isIntersecting:true, intersectionRatio:1}]);
  await new Promise(r => setTimeout(r, 600));
  const cachedHit = events.find(e => e.id === '1' && e.v === '訳済みの題');
  const freshHit = events.find(e => e.id === '2' && e.v === '新しい題');
  if (!cachedHit || !freshHit || cachedHit.ms >= 260 || freshHit.ms < 400) {
    throw new Error(endpoint + ' bad timings: ' + JSON.stringify({cachedHit, freshHit, events}));
  }
}
Promise.all([run('/api/worktrees'), run('/view/worktrees')]).then(() => console.log('OK'));
"""
    proc = subprocess.run(['node', '-e', script, str(js_path)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert 'OK' in proc.stdout
