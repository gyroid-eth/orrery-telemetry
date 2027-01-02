"""Real phone page with finite, synthetic APIs only."""
from contextlib import contextmanager
import base64
import json
import os
import re
import socket
import threading
import time
import urllib.request
from urllib.parse import parse_qs, urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from dashboard.mobile_relay import CSP, PANE_CSP, SHELL_CSP, HTML_HOST, HTML_HOST_CSP, static_assets
from test_dashboard_help_map import _WebSocket

ROOT = Path(__file__).resolve().parents[1]


def wait_until(page, expression):
    """Playwright's wait_for_function fails unless its first look already succeeds: the page's
    policy blocks the check it would repeat there. Ask again from here."""
    for _ in range(120):
        if page.evaluate(expression):
            return
        page.wait_for_timeout(50)
    raise AssertionError(expression)


RESULT = '**Benchmark result**\n\nThe larger cache improves throughput on long inputs. The short runs stay stable.\n\n| Input | Small | Large |\n|---|---:|---:|\n| 512 | 151 | 149 |\n| 4K | 573 | 588 |\n| 16K | 996 | 985 |\n\nRun the same inputs with `--repeat 3`:\n\n```sh\npython bench.py --repeat 3\n  --cache 512K\n```'


MAIL_MARKDOWN = '''## Release checks

**Ready** for review.

| Check | Previous package | Current signed package | Regression threshold | Follow-up owner |
| --- | --- | --- | --- | --- |
| Browser reconnect | 8 of 8 | 8 of 8 | All runs pass | Browser QA |
| Keyboard focus | Needs review | Verified | Focus restored | Accessibility |

- Confirm the signed archive.
- Keep the rollout on hold.

```sh
python verify.py --release staging
```

[Report](/workspace/release/report.md) and [Release guide](https://example.test/guide).

Literal HTML: <em data-fixture>sample</em>.
'''

def assert_mail_markdown(js, selector, *, probed=False):
    result = js("""(selector => {
        const body=document.querySelector(selector), table=body.querySelector('.conversation-table-scroll');
        const path=body.querySelector('[data-path-candidate="/workspace/release/report.md"]');
        const link=body.querySelector('a');
        const width=table.clientWidth;
        table.scrollLeft=table.scrollWidth;
        return {
            heading:body.querySelector('h2').textContent,
            emphasis:[body.querySelector('strong').textContent,getComputedStyle(body.querySelector('strong')).display],
            rows:body.querySelectorAll('table tr').length,
            items:body.querySelectorAll('li').length,
            code:body.querySelector('pre').textContent,
            path:path?[path.textContent,path.tagName,path.getAttribute('href')]:
                [...body.querySelectorAll('p')].some(p=>p.firstChild?.nodeType===Node.TEXT_NODE&&
                    p.firstChild.textContent.startsWith('Report')),
            link:[link.href,link.rel],
            literal:body.textContent.includes('<em data-fixture>sample</em>')&&!body.querySelector('[data-fixture]'),
            contained:table.scrollLeft>0&&table.scrollWidth>width&&body.scrollWidth<=body.clientWidth+1,
        };
    })(""" + json.dumps(selector) + ')')
    assert result == dict(heading='Release checks', emphasis=['Ready', 'inline'], rows=3, items=2,
                         code='python verify.py --release staging\n', path=True if probed else ['Report', 'SPAN', None],
                         link=['https://example.test/guide', 'noopener noreferrer'], literal=True,
                         contained=True), result


@contextmanager
def serve_reader(session=None, root=None):
    base = Path(root) if root else ROOT
    assets = static_assets(base / 'dashboard')
    css = re.search(r'<style id="agentstack-dashboard-styles">(.*?)</style>', (base / 'dashboard/index.html').read_text(), re.S)[1].encode()
    agent = dict(name='SampleAgent', provider='openai', model='', running=True, state='run', act_state='work', retired=False, ctx_used=30, last_active=None)
    source = dict(status='available', observed_at=time.time(), age_seconds=0)
    snapshot = dict(schema=1, window='day', observed_at=time.time(), sources={k: source for k in ['agents', 'graph', 'mail']}, agents=[agent], period=dict(seconds=86400, activity_unknown=0), graph=dict(nodes=[agent], edges=[], spawn=[], degraded=False, unrepresented_edges=0), timeline=dict(scope='0'*32, mail=[], states=[], events_truncated=False, edges_truncated=False, states_truncated=False))
    events = [dict(id='result', kind='text', role='assistant', text=RESULT, ts='2026-01-01T08:45:00Z'), dict(id='request', kind='text', role='user', text='Please check the large cache once more.', ts='2026-01-01T08:45:30Z'), dict(id='question', kind='text', role='assistant', text='Use the same inputs for the next run?', ts='2026-01-01T08:46:00Z')]
    state = dict(events=events, error=None, preview_error=False, calls=[], get_calls=[], mail=None, draft='', snapshot=snapshot)
    state.update(session or {})
    if 'live_row' in state:
        agent.clear()
        agent.update(state['live_row'])
    elif session:
        agent.update(state.get('agent_fields', {}))
        agent.update(browser_use=False, computer_use_reason='Screen relay mode could not be verified')
    choice = dict(choice='fixture-choice', name='SampleAgent', pane_label='Window 0 · pane 0', revision='fixture-revision')
    if state.get('resume'):
        agent.update(running=False, state='gone', act_state=None)
        state['targets']=[]
    def terminal_contract():
        return dict(contract='orrery-mobile-pane-v1', epoch=state.get('terminal_epoch','fixture-epoch'))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, data, mime='application/json', status=200):
            if not isinstance(data, bytes):
                data = json.dumps(data,ensure_ascii=False).encode()
            # Like the relay, serve byte ranges so the player can seek past zero.
            part = mime == 'video/webm' and re.fullmatch(r'bytes=(\d+)-(\d*)', self.headers.get('Range', ''))
            self.send_response(206 if part else status)
            if part:
                start, end = int(part[1]), min(int(part[2] or len(data)), len(data)-1)
                self.send_header('Accept-Ranges', 'bytes')
                self.send_header('Content-Range', f'bytes {start}-{end}/{len(data)}')
                data = data[start:end+1]
            self.send_header('Content-Type', mime)
            path = urlsplit(self.path).path
            self.send_header('Content-Security-Policy', {'/': SHELL_CSP, '/reader-pane': PANE_CSP, '/view/conversation/html-host': HTML_HOST_CSP}.get(path, CSP))
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split('?')[0]
            state['get_calls'].append(self.path)
            if 'sticker_transport' in state and path.endswith(('/view/stickers','/view/conversation/preview')):
                status, data = state['sticker_transport'](self.path)
                return self.send(data, status=status)
            if state.get('reader_peer'):
                path = path.removeprefix('/view/peer-relay/'+state['reader_peer'])
            if path.endswith('/model-inventory') and 'inventory' in state:
                if path.startswith('/view/peer-relay/') and 'peer_inventory' in state:
                    return self.send(state['peer_inventory'])
                return self.send(state['inventory'])
            if path == '/view/demo-identity':
                return self.send(dict(users=['mira'],hosts=['mira-node']),status=503 if state.get('identity_error') else 200)
            if path == '/view/demo':
                if state.get('demo_delay'):time.sleep(state['demo_delay'])
                return self.send(state.get('demo',dict(version=1,supported=True,on=False,words=[],identity=None)), status=503 if state.get('demo_error') else 200)
            if path in {'/demo-mask.js','/demo-mode.js'} and os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
                filename={'/demo-mask.js':'demo_mask.js','/demo-mode.js':'demo_mode.js'}[path]
                return self.send((Path(os.environ['ORRERY_DEMO_BRIDGE_ROOT'])/filename).read_bytes(),'text/javascript')
            if path in {'/view/conversation/document-changes.js','/view/conversation/workbook.js'} and os.environ.get('ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT'):
                file = Path(os.environ['ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT']) / ('conversation_workbook.js' if path.endswith('workbook.js') else 'conversation_document_changes.js')
                return self.send(file.read_bytes(), 'text/javascript')
            if path in {'/mail_graph_effects.js','/mail_graph_effects.css'}:
                gate=state.get('graph_asset_gate')
                if gate:
                    gate.wait(8)
                    state['graph_asset_completed']=True
                    return self.send(b'',status=404)
                root=os.environ.get('ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT')
                if root:
                    mime='text/css' if path.endswith('.css') else 'text/javascript'
                    return self.send((Path(root)/path[1:]).read_bytes(),mime)
            if path == '/view/message' and parse_qs(urlsplit(self.path).query).get('mode')==['subject']:
                return self.send(state.get('graph_subject',{}),status=200 if 'graph_subject' in state else 404)
            if path == '/view/message' and state['mail']:
                return self.send(dict(event=state['mail'], subject='Fixture subject', body=state.get('message_body','Fixture message body'), subject_truncated=False, body_truncated=False))
            if path == '/view/mail' and (state['mail'] or state.get('mail_page')):
                if 'preview=1' in self.path and state.get('legacy_mail'):
                    return self.send({}, status=400)
                return self.send(dict(window='day', scope=snapshot['timeline']['scope'], direction='both', events=state.get('mail_page') or [state['mail']],
                                      next_cursor=state.get('mail_next')))
            if path == '/view/history':
                return self.send(dict(enabled=state.get('history_enabled', True)))
            if path == '/view/quotas':
                payload = state.get('usage')
                return self.send(payload or {}, status=200 if payload else 503)
            if path == '/view/spawn' and state.get('spawn_catalog'):
                return self.send(state['spawn_catalog'])
            if path == '/view/peer-snapshot':
                return self.send(state.get('peer_snapshot') or dict(
                    configured=False, version=1, machines=[], agents=[], messages=[]))
            if path.startswith('/view/peer-relay/'):
                slug, _, tail = path[len('/view/peer-relay/'):].partition('/')
                entry = state.get('peer_relay', {}).get(slug, {})
                tail = '/' + tail
                if tail == '/view/message' and 'mail' in entry:
                    key = parse_qs(urlsplit(self.path).query)['event'][0]
                    for item in entry['mail']:
                        if key == item['key']:
                            return self.send(dict(event=item, subject='Peer message', body='Mail from beta'))
                if tail == '/view/mail' and 'mail' in entry:
                    return self.send(dict(window='day', events=entry['mail'], next_cursor=None))
                if tail == '/view/spawn':
                    catalog = entry.get('catalog')
                    return self.send(catalog or {'error': 'launch_unavailable'},
                                     status=200 if catalog else 503)
                if tail in {'/view/spawn/dirs', '/view/spawn/dir-search'}:
                    query = parse_qs(urlsplit(self.path).query)
                    directory = int(query.get('directory', ['0'])[0])
                    listing = (entry.get('dirs', {}).get(directory) if tail.endswith('/dirs')
                               else entry.get('search', {}).get((directory, query['q'][0])))
                    return self.send(listing or {'error': 'folder_unavailable'},
                                     status=200 if listing else 404)
                if tail == '/view/spawn/status':
                    status = entry.get('status')
                    return self.send(status or {'error': 'launch_unavailable'},
                                     status=200 if status else 404)
                return self.send({'ok': False, 'error': 'not_found'}, status=404)
            if path in {'/view/spawn/dirs', '/view/spawn/dir-search'}:
                query = parse_qs(urlsplit(self.path).query)
                directory = int(query.get('directory', ['0'])[0])
                if path == '/view/spawn/dirs':
                    listing = state.get('spawn_dirs', {}).get(directory)
                else:
                    listing = state.get('spawn_search', {}).get((directory, query['q'][0]))
                return self.send(listing or {'error': 'folder_unavailable'}, status=200 if listing else 404)
            if path == '/view/snapshot':
                return self.send(snapshot)
            if path == '/view/agent-identity' and 'live_identity' in state:
                time.sleep(state.get('identity_delay', 0))
                return self.send(dict(ok=True, found=True, name='SampleAgent', **state['live_identity']))
            if path == '/view/conversation':
                query=parse_qs(urlsplit(self.path).query)
                agent=query.get('name',['SampleAgent'])[0]
                if state['error']:
                    return self.send(dict(ok=False, error=state['error']),status=state.get('error_status',200))
                token=query.get('page',[None])[0]
                if token and state.get('older_gate'):state['older_gate'].wait(20)
                page=(state.get('conversation_pages',{}).get(token) if token else
                      dict(events=state['events'], older=state.get('older')))
                if page is None:
                    return self.send(dict(ok=False, error='page_expired'), status=410)
                return self.send(dict(ok=True, agent=agent, provider=state.get('provider',''),
                                      limited=False, tail_only=False, **page))
            if path == '/view/terminal':
                features = {'session_controls':True} if state.get('session') else {}
                if state.get('resume'):features['session_resume']=True
                if state.get('session_speed'):features['session_speed']=True
                if state.get('steer') and self.headers.get('X-ORRERY-Mobile-Steer')=='1':features['steer']=True
                return self.send(dict(terminal_contract(), api=31, supported='legacy-managed-pane',
                                      enabled=not state.get('read_only'), ack='tmux-command-accepted', **features))
            if path == '/view/conversation/html-host':
                return self.send(HTML_HOST, 'text/html')
            if path in state.get('visual_assets', {}):
                return self.send(state['visual_assets'][path], 'text/javascript')
            if path == '/view/conversation/document-media' and state.get('silent_video'):
                return self.send(state['silent_video'], 'video/webm')
            if path == '/view/conversation/document-media' and state.get('pdf_bytes'):
                return self.send(state['pdf_bytes'], 'application/pdf')
            if path == '/view/conversation/preview':
                if 'previews' in state:
                    return self.send(state['previews'][parse_qs(urlsplit(self.path).query)['ref'][0]])
                preview=state.get('file_preview',dict(ok=True, kind='text', text='File contents', notice='Current file, not a recorded snapshot.'))
                if 'thumbnail=1' in self.path and preview.get('kind')=='image':
                    from dashboard.mobile_history import thumbnail_preview
                    preview=thumbnail_preview(preview)
                return self.send(preview)
            if path == '/view/conversation/diff':
                ref = parse_qs(urlsplit(self.path).query).get('ref', [''])[0]
                diff = state.get('step_diffs', {}).get(ref)
                if state.get('step_diff_gate'):
                    state['step_diff_gate'].wait(4)
                return self.send(diff or dict(ok=False, error='diff_expired'), status=200 if diff else 410)
            if path == '/view/conversation/detail':
                ref = parse_qs(urlsplit(self.path).query).get('ref', [''])[0]
                detail = state.get('step_details', {}).get(ref)
                if state.get('step_detail_gate'):
                    state['step_detail_gate'].wait(4)
                return self.send(detail or dict(ok=False, error='detail_expired'), status=200 if detail else 410)
            if path == '/portraits/photo/Curie.png':
                return self.send(assets['/portraits/Curie.png'][0].read_bytes(),'image/png')
            if path == '/view/portrait' and state.get('portrait'):
                return self.send(state['portrait'], 'image/png')
            if path == '/network.css':
                return self.send(css, 'text/css')
            if path in assets:
                p, mime = assets[path]
                return self.send(p.read_bytes(), mime)
            return self.send(b'', status=404)

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))))
            if 'sticker_transport' in state and self.path.endswith(('/view/stickers/reply','/view/conversation/image-region')):
                status, data = state['sticker_transport'](self.path, payload)
                return self.send(data, status=status)
            if self.path.endswith('/model-control') and 'inventory' in state:
                state.setdefault('controls', []).append((self.path, payload))
                return self.send(state.get('control', {'ticket': 'b'*32}), status=state.get('control_status', 202))
            operation = self.path.rsplit('/', 1)[-1]
            if state.get('reader_peer'):
                state.setdefault('post_paths', []).append(self.path)
            if self.path == '/view/conversation/image-region' and state.get('crop'):
                state.setdefault('crops', []).append(payload)
                return self.send(state['crop'], status=state.get('crop_status', 200))
            if self.path == '/view/conversation/path?click=1':
                if 'clicked_ref' not in state:
                    return self.send(dict(ok=False, error='invalid_query'), status=400)
                state.setdefault('clicks', []).append(payload)
                return self.send(dict(ok=True, ref=state['clicked_ref']))
            if self.path == '/view/conversation/path' or (state.get('reader_peer') and
                    self.path == '/view/peer-relay/'+state['reader_peer']+'/view/conversation/path'):
                state.setdefault('path_calls', []).append(payload)
                if 'texts' in payload:
                    paths = []
                    for text in payload['texts']:
                        match = next((item for item in state.get('path_files', [])
                                      if text.startswith(item)), None)
                        target = state.get('path_targets', {}).get(match, match)
                        paths.append({'shown': match, 'path': target} if match else None)
                    return self.send(dict(ok=True, paths=paths))
                preview = state.get('path_previews', {}).get(payload.get('path'))
                return self.send(preview or dict(ok=False, error='preview_path_denied'))
            if self.path == '/view/terminal/session':
                if not state.get('session'):
                    return self.send(dict(error='input_unavailable'), status=503)
                state['calls'].append((operation, payload))
                response = dict(terminal_contract(), ok=True)
                action = payload['action']
                if action == 'view':
                    stopped=bool(state.get('resume') and not agent['running'])
                    effect='resume' if stopped else 'restart'
                    controls = dict(
                        computer_use=dict(value='view' if stopped else ('off' if state.get('computer_off') else None), action=effect, options=['off', 'view', 'control'],
                                          reason='', observation='' if stopped else 'Screen relay mode could not be verified', unavailable=state.get('computer_unavailable', {})),
                        browser_use=dict(value='off', action=effect, options=['off', 'temporary'] + (['ego'] if state.get('browser_ego') else []),
                                         reason='', observation='', unavailable={'personal':'My Browser is unavailable'}),
                    )
                    features = {'permission_batch':True} if state.get('permission_batch') else {}
                    if 'exit_after_turn' in state:features['exit_after_turn'] = state['exit_after_turn']
                    resume_fields = {} if not payload.get('resume') else dict(
                        can_resume=stopped and not state.get('resume_reason'), resume_reason=state.get('resume_reason',''))
                    return self.send(dict(response, controls=controls, can_exit=not stopped, ticket='a'*32,
                                          managed_launch=False, **features, **resume_fields))
                state['gate'].wait(5)
                if action == 'resume' and 'resume_error' in state:
                    return self.send(dict(response, ok=False, error=state['resume_error']))
                if action == 'exit' and 'exit_reply' in state:
                    return self.send({**response, **state['exit_reply']})
                if action == 'exit':
                    return self.send(dict(response, ok=False, error='The session no longer exists'))
                if state.get('resume') and not agent['running']:
                    agent.update(running=True, state='run', act_state='work')
                    state['targets']=[choice]
                    return self.send(dict(response, result='resumed', warning=''))
                return self.send(dict(response, result='restarted', warning=''))
            state['calls'].append((operation, payload))
            if self.path.startswith('/view/peer-relay/') and self.path.endswith('/view/spawn'):
                state.setdefault('peer_posts', []).append((self.path, payload))
                slug = self.path.split('/')[3]
                receipt = state.get('peer_relay', {}).get(slug, {}).get('receipt')
                return self.send(receipt or {'state': 'unknown'})
            if self.path == '/view/spawn' and state.get('spawn_receipt'):
                return self.send(state['spawn_receipt'])
            contract = terminal_contract()
            if 'terminal_request' in state:
                return self.send(state['terminal_request'](operation, payload))
            targets = state.get('targets', [choice])
            selected = next((t for t in targets if t['choice'] == payload.get('choice')), None)
            if state.get('reject_stale_terminal') and (payload.get('epoch') != contract['epoch']
                    or operation in {'preview','prepare'} and selected is None):
                return self.send(dict(error='input_unavailable'),status=503)
            selected = selected or choice
            if operation == 'targets':
                if state.get('workspace'):
                    targets = [target for target in targets if target['name'] == payload.get('name')]
                return self.send(dict(contract, targets=targets))
            if operation == 'keys':
                gate = state.get('key_gate')
                if gate:
                    gate.wait(5)
                return self.send(dict(contract, target=selected, state='accepted', key=payload['key']))
            if operation == 'interrupt':
                gate = state.get('interrupt_gate')
                if gate:
                    gate.wait(5)
                return self.send(dict(contract, target=selected, state=state.get('interrupt_state','accepted')))
            if operation == 'queue':
                if not state.get('native_queue'):
                    return self.send(dict(error='input_unavailable'), status=404)
                action = payload['action']
                if action == 'capability':
                    return self.send(dict(contract, native_queue=True))
                if action == 'queue':
                    if outcome := state.get('native_queue_outcome'):
                        extra = {'error': state['queue_error']} if 'queue_error' in state else {}
                        return self.send(dict(contract, state=outcome, **extra))
                    state['queue_tail'] = payload['text']
                    state['queue_id'] = os.urandom(16).hex()
                matches = (state.get('queue_tail') == payload['text'] and
                           (action == 'queue' or state.get('queue_id') == payload.get('queueId')))
                if action == 'promote' and matches:
                    state['queue_tail'] = None
                    if state.get('promote_outcome'):
                        return self.send(dict(contract, state=state['promote_outcome']))
                return self.send(dict(contract, state='accepted' if matches else 'refused',
                                      **({'queueId':state['queue_id']} if matches else {})))
            if operation == 'preview':
                if state.get('preview_failures',0):
                    state['preview_failures'] -= 1
                    return self.send(dict(error='input_unavailable'),status=503)
                request_data=payload
                payload=dict(contract, target=selected, text=state.get('preview_text', 'Generated terminal tail\nReady.'), max_lines=state.get('preview_lines',120), max_bytes=state.get('preview_bytes',12288), observed_at=time.time())
                history=state.get('preview_history')
                if history is not None:
                    take=request_data.get('lines',state.get('preview_lines',200))
                    payload['max_lines'],payload['max_bytes']=take,state.get('preview_bytes',16384)
                    if 'offset' in request_data:
                        rows=state.get('preview_snapshot_rows')
                        if request_data['offset']==0 or request_data.get('snapshot')!=state.get('preview_snapshot'):
                            rows=list(history)
                            state['preview_snapshot']='snap%d' % (state.get('preview_snapshot_seq',0)+1)
                            state['preview_snapshot_seq']=state.get('preview_snapshot_seq',0)+1
                            state['preview_snapshot_rows']=rows
                        offset=request_data['offset']
                        start=max(0,len(rows)-offset-take)
                        end=max(0,len(rows)-offset)
                        payload['text']='\n'.join(rows[start:end])
                        payload['snapshot']=state['preview_snapshot']
                        payload['offset']=min(len(rows),offset+(end-start))
                        payload['at_top']=start==0
                        payload['clipped']=bool(state.get('preview_clipped'))
                        if state.get('preview_page_empty') and offset>0 and take>22:
                            payload['text']='';payload['truncated']=True;payload['at_top']=False
                        else:
                            payload['truncated']=False
                    else:
                        rows=list(history)
                        payload['text']='\n'.join(rows[-take:])
                        payload['history']=bool(state.get('preview_tail_history',True))
                        payload['truncated']=False
                    payload['controls_removed']=False
                if state.get('question') is not None:payload['question']=state['question']
                if state.get('approval') is not None:payload['approval']=state['approval']
                return self.send(payload, status=503 if state['preview_error'] else 200)
            if operation == 'image':
                if payload.get('image') is None:
                    return self.send(dict(contract,target=selected,enabled=state.get('images',False)))
                attempt = sum(op == 'image' and body.get('image') is not None for op, body in state['calls'])
                if state.get('image_error') and attempt == state.get('image_error_at', attempt):
                    return self.send(dict(error=state['image_error']),status=403)
                paths = state.get('image_paths')
                path = paths[attempt - 1] if paths else '/workspace/.orrery-input-images/'+'a'*32+'.png'
                return self.send(dict(contract,target=selected,enabled=True,path=path))
            if operation == 'file':
                file = payload.get('file')
                if file is None:
                    return self.send(dict(contract,target=selected,enabled=state.get('files',False)))
                if not state.get('files',False):
                    return self.send(dict(error='file_workspace_unavailable'),status=503)
                path = '/workspace/.orrery-input-files/'+'b'*32+'.'+file['format']
                return self.send(dict(contract,target=selected,enabled=True,path=path))
            if operation == 'prepare':
                state['draft'] = payload['text']
                state['prepared_target'] = selected
                state['prepared_mode'] = {'mode':'steer'} if payload.get('mode')=='steer' else {}
                if state['prepared_mode']:
                    state['steer_version']=self.headers.get('X-ORRERY-Mobile-Steer')
                    assert state['steer_version'] in ('1','2')
                return self.send(dict(contract, state='prepared', target=selected, text=payload['text'], expires_in=30,
                                      intent='fixture-intent', confirmation='fixture-confirmation', **state['prepared_mode']))
            if operation == 'commit':
                mode=state.get('prepared_mode',{})
                if mode:assert self.headers.get('X-ORRERY-Mobile-Steer')==state['steer_version']
                return self.send(dict(contract, state=state.get('commit_state','accepted'), target=state.get('prepared_target',choice), intent='fixture-intent',
                                      commit_received_ms=int(time.time()*1000), **mode,
                                      **({'error':state['commit_error']} if 'commit_error' in state else {})))
            if operation == 'status' and state.get('receipt_state'):
                mode=state.get('prepared_mode',{})
                if mode:assert self.headers.get('X-ORRERY-Mobile-Steer')=='1'
                return self.send(dict(contract, state=state['receipt_state'], target=state.get('prepared_target',choice), intent='fixture-intent', **mode))
            return self.send(dict(contract, state='cancelled'))

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', state
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def phone(request):
    cdp = os.environ.get('ORRERY_CDP_URL')
    if not cdp:
        pytest.skip('ORRERY_CDP_URL is required for the real phone page')
    parameters = getattr(request, 'param', (390, 844))
    session = parameters if isinstance(parameters, dict) else {}
    size = (390, 844) if isinstance(parameters, dict) else parameters
    with serve_reader(session) as (origin, state):
        yield from cdp_reader(cdp, origin, size, state)


def hold_image_response(js, attempt=1):
    """Delay delivery of a completed image response across a view change."""
    js("""(()=>{
      const send=XMLHttpRequest.prototype.send;
      let count=0;
      XMLHttpRequest.prototype.send=function(body){
        if(typeof body==='string'&&body.includes('"image":')&&++count===ATTEMPT){
          const loaded=this.onload;
          this.onload=()=>{window.releaseImage=()=>loaded.call(this)};
        }
        return send.call(this,body);
      };
    })()""".replace('ATTEMPT',str(attempt)))


def fail_snapshot_fetch(js, wait, *, elapsed_seconds):
    js(f"""(() => {{
      const now=performance.now.bind(performance);
      performance.now=()=>now()+{elapsed_seconds * 1000};
      const request=window.fetch.bind(window);
      window.fetch=async(url,...options)=>{{
        if(String(url).startsWith('/view/snapshot?'))throw new TypeError('Fixture snapshot fetch failed');
        return request(url,...options);
      }};
      document.dispatchEvent(new Event('visibilitychange'));
    }})()""")
    wait("document.querySelector('#health').textContent.includes('Observations unavailable. The last snapshot is retained.')")


def cdp_reader(cdp, origin, size, state):
    tab = client = None
    old_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(30)
    try:
        tab = json.load(urllib.request.urlopen(urllib.request.Request(cdp + '/json/new?about:blank', method='PUT')))
        client = _WebSocket(tab['webSocketDebuggerUrl'])
        for method in ['Page.enable', 'Runtime.enable', 'Network.enable']:
            client.call(method)
        client.call('Network.setCacheDisabled', cacheDisabled=True)
        if state.get('timezone'):
            client.call('Emulation.setTimezoneOverride', timezoneId=state['timezone'])
        if state.get('block_quota'):
            client.call('Network.setBlockedURLs', urls=['*/view/quotas*'])
        client.call('Emulation.setFocusEmulationEnabled', enabled=True)
        width, height = size
        client.call('Emulation.setDeviceMetricsOverride', width=width, height=height, deviceScaleFactor=2, mobile=True)
        if state.get('capture_voice'):
            client.call('Page.addScriptToEvaluateOnNewDocument', source="""
                Object.defineProperty(window,'OrreryReaderVoice',{configurable:true,set(api){
                  const create=api.create;
                  api.create=options=>{window.voiceTest=options;return create(options)};
                  Object.defineProperty(window,'OrreryReaderVoice',{value:api});
                }})""")
        client.call('Page.navigate', url=origin+'/')

        def js(expression):
            result = client.call('Runtime.evaluate', expression=expression, returnByValue=True, awaitPromise=True)
            assert not result.get('exceptionDetails'), result
            return result.get('result', {}).get('value')

        def wait(expression, timeout=6):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                if js(f'document.documentElement&&({expression})'):  # Null for a moment after a reload.
                    return
                time.sleep(.03)
            raise AssertionError(expression + ': ' + str(js("document.querySelector('#terminal-sheet').innerText")))

        header = 'History enabled' if state.get('read_only') else 'History · Terminal'
        wait("typeof OrreryMobileTerminal!=='undefined'&&document.querySelector('body>header>span').textContent===" + repr(header), timeout=15)
        # CDP awaits the result weakly. Keep the opening promise reachable until
        # Runtime.evaluate returns, without retrying or swallowing rejections.
        name = state['live_row']['name'] if 'live_row' in state else 'SampleAgent'
        js("window.__fixtureOpening=OrreryMobileTerminal.open("+json.dumps(name)+")")
        js("delete window.__fixtureOpening")
        if 'live_row' not in state:
            wait("document.querySelector('[data-id=question]')!==null")
        js('document.fonts.ready')
        yield client, js, wait, state
    finally:
        if client:
            client.close()
        if tab:
            urllib.request.urlopen(cdp + '/json/close/' + tab['id']).close()
        socket.setdefaulttimeout(old_timeout)


AREA = """(()=>{const r=document.querySelector('.conversation-list').getBoundingClientRect(),w=innerWidth,h=innerHeight;let area=Math.max(0,Math.min(w,r.right)-Math.max(0,r.left))*Math.max(0,Math.min(h,r.bottom)-Math.max(0,r.top));for(const el of document.querySelectorAll('.reader-bar,.reader-input-bar')){const o=el.getBoundingClientRect();area-=Math.max(0,Math.min(r.right,o.right)-Math.max(r.left,o.left))*Math.max(0,Math.min(r.bottom,o.bottom)-Math.max(r.top,o.top));}return 100*area/(w*h);})()"""


def test_terminal_key_row_sends_one_key_and_refreshes(phone):
    client, js, wait, state = phone
    js("document.querySelector('[aria-label=Terminal]').click()")
    wait("document.querySelectorAll('.terminal-key').length===6")
    shot = os.environ.get('ORRERY_SHOT_DIR')
    if shot:
        Path(shot).mkdir(parents=True, exist_ok=True)
        js("document.querySelector('.terminal-keys').style.display='none'")
        before = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
        (Path(shot) / 'terminal-keys-before.png').write_bytes(base64.b64decode(before['data']))
        js("document.querySelector('.terminal-keys').style.display=''")
        after = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
        (Path(shot) / 'terminal-keys-after.png').write_bytes(base64.b64decode(after['data']))
    assert js("[...document.querySelectorAll('.terminal-key')].map(b=>b.dataset.key)") == [
        'up', 'down', 'left', 'right', 'enter', 'esc']
    assert js("[...document.querySelectorAll('.terminal-key')].map(b=>b.title)") == [
        'Move up', 'Move down', 'Move left', 'Move right', 'Enter', 'Escape']
    assert js("document.querySelector('.terminal-key[data-key=up] svg')!==null") is True
    assert js("document.querySelector('.terminal-key[data-key=esc]').textContent") == 'Esc'
    before = js("document.querySelector('.terminal-keys').getBoundingClientRect().bottom")
    field = js("document.querySelector('#terminal-text').getBoundingClientRect().top")
    assert before <= field
    calls = len([c for c in state['calls'] if c[0] == 'preview'])
    js("document.querySelector('.terminal-key[data-key=enter]').click()")
    wait("document.querySelector('.terminal-key[data-key=enter]').disabled===false")
    sent = [c for c in state['calls'] if c[0] == 'keys']
    assert len(sent) == 1 and sent[0][1]['key'] == 'enter'
    assert sent[0][1]['choice'] == 'fixture-choice' and sent[0][1]['revision'] == 'fixture-revision'
    wait("document.querySelectorAll('.terminal-key[disabled]').length===0", timeout=12)
    assert any(c[0] == 'preview' for c in state['calls'][len(state['calls']) - 3:])


def test_closing_while_a_key_is_in_flight_clears_the_busy_state(phone):
    client, js, wait, state = phone
    js("document.querySelector('[aria-label=Terminal]').click()")
    wait("document.querySelectorAll('.terminal-key').length===6")
    gate = threading.Event()
    state['key_gate'] = gate
    js("document.querySelector('.terminal-key[data-key=enter]').click()")
    wait("document.querySelector('.terminal-key[data-key=enter]').disabled===true")
    js("document.querySelector('[aria-label=\"Close Conversation\"]').click()")
    wait("document.querySelector('#terminal-sheet').open===false")
    state['key_gate'] = None
    gate.set()
    time.sleep(.2)
    js("OrreryMobileTerminal.open('SampleAgent')")
    js("document.querySelector('[aria-label=Terminal]').click()")
    wait("document.querySelectorAll('.terminal-key').length===6")
    wait("document.querySelectorAll('.terminal-key[disabled]').length===0", timeout=12)


READY_APPROVAL = dict(state='ready', title='Bash command', body='echo approved\n' + 'line ' * 80,
                      reason='A hook needs confirmation.\nIt wraps here.', token='a' * 32,
                      choices=[dict(id=1, label='Yes'),
                               dict(id=2, label='No, and tell Claude what to do differently', tell=True)],
                      selected=1, default=1)


def test_phone_approval_ready_renders_and_sends_choice(phone):
    client, js, wait, state = phone
    state['approval'] = dict(READY_APPROVAL)
    js("document.querySelector('[aria-label=Terminal]').click()")
    wait("document.querySelector('.reader-question')?.textContent.includes('Approval needed')", timeout=10)
    wait("document.querySelectorAll('.reader-question-choice').length===2")
    assert 'A hook needs confirmation' in js("document.querySelector('.reader-approval-reason').textContent")
    assert js("document.querySelector('.reader-approval-command').textContent").startswith('echo approved')
    js("(()=>{const b=document.querySelector('.reader-question-choice');b.click();b.click()})()")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not [c for c in state['calls'] if c[0] == 'commit']:
        time.sleep(.03)
    prepared = [c for c in state['calls'] if c[0] == 'prepare'][-1][1]
    assert prepared['question'] == dict(token='a' * 32, choice=1)
    assert [op for op,_ in state['calls'] if op in ('prepare','commit')] == ['prepare','commit']


def test_phone_approval_changed_request_is_not_answered(phone):
    _, js, wait, state = phone
    state['approval'] = dict(READY_APPROVAL)
    wait("!!document.querySelector('.reader-question-choice')")
    js("window.oldChoice=document.querySelector('.reader-question-choice')")
    state['approval'] = dict(READY_APPROVAL, token='b' * 32, body='Updated request')
    wait("document.querySelector('.reader-approval-command')?.textContent==='Updated request'", timeout=10)
    js("oldChoice.click()")
    wait("document.querySelector('.terminal-message').textContent.includes('Nothing sent')")
    assert not [op for op, _ in state['calls'] if op in ('prepare', 'commit')]


def test_phone_approval_terminal_shows_reason_and_open_terminal(phone):
    client, js, wait, state = phone
    state['approval'] = dict(state='terminal', title='Bash command', body='', reason='A hook needs confirmation.',
                             message='Approval needs terminal review — the recorded command is unavailable')
    wait("document.querySelector('.reader-question')?.textContent.includes('Approval needs terminal review')", timeout=10)
    assert 'A hook needs confirmation' in js("document.querySelector('.reader-approval-reason').textContent")
    assert js("document.querySelector('.reader-approval-terminal').textContent") == 'Open terminal'
    assert js("document.querySelectorAll('.reader-question-choice').length") == 0
    js("document.querySelector('.reader-approval-terminal').click()")
    wait("document.querySelector('.reader-approval-terminal')===null")


def test_phone_approval_card_clears_after_each_request(phone):
    _, js, wait, state = phone
    js("document.querySelector('[aria-label=Terminal]').click()")
    wait("document.querySelector('#terminal-output')?.textContent.includes('Generated terminal tail')")
    js("window.questionHost = document.querySelector('.reader-question')")
    for number in (1, 2):
        state['approval'] = dict(state='terminal', title='dsh approval', body='', reason='',
                                 message='Approval needs terminal review')
        wait("document.querySelector('.reader-question:not([hidden])')?.textContent.includes('dsh approval')",
             timeout=10)
        state['approval'] = None
        state['preview_text'] = f'Ready after request {number}'
        wait("document.querySelector('#terminal-output')?.textContent===" + json.dumps(state['preview_text']),
             timeout=10)
        wait("document.querySelector('.reader-question')===window.questionHost && window.questionHost.hidden",
             timeout=10)
    assert not [operation for operation, _ in state['calls'] if operation in ('prepare', 'commit', 'keys')]


def test_phone_approval_screenshots(phone):
    import base64
    shot = os.environ.get('ORRERY_SHOT_DIR')
    if not shot:
        pytest.skip('set ORRERY_SHOT_DIR to capture the phone approval frames')
    client, js, wait, state = phone
    Path(shot).mkdir(parents=True, exist_ok=True)
    state['approval'] = dict(READY_APPROVAL)
    js("document.querySelector('[aria-label=Terminal]').click()")
    wait("document.querySelector('.reader-question')?.textContent.includes('Approval needed')", timeout=10)
    for theme in ('dark', 'light'):
        if theme == 'light':
            js("document.querySelector('#mobile-theme').click()")
            wait("document.documentElement.dataset.colorTheme==='light'")
        else:
            wait("document.documentElement.dataset.colorTheme==='dark'")
        image = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
        (Path(shot) / ('phone-approval-ready-' + theme + '.png')).write_bytes(base64.b64decode(image['data']))
    state['approval'] = dict(state='terminal', title='Bash command', body='', reason='A hook needs confirmation.',
                             message='Approval needs terminal review — the recorded command is unavailable')
    wait("document.querySelector('.reader-question')?.textContent.includes('Approval needs terminal review')", timeout=10)
    for theme in ('dark', 'light'):
        if theme == 'light':
            js("document.querySelector('#mobile-theme').click()")
            wait("document.documentElement.dataset.colorTheme==='light'")
        else:
            if js("document.documentElement.dataset.colorTheme")!='dark':
                js("document.querySelector('#mobile-theme').click()")
                wait("document.documentElement.dataset.colorTheme==='dark'")
        image = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
        (Path(shot) / ('phone-approval-terminal-' + theme + '.png')).write_bytes(base64.b64decode(image['data']))


@pytest.mark.parametrize('flag', ['tell', 'other'])
def test_phone_approval_tell_claude_opens_terminal(phone, flag):
    client, js, wait, state = phone
    choice = dict(id=2, label='No, and tell Claude what to do differently', **{flag: True})
    state['approval'] = dict(READY_APPROVAL, choices=[dict(id=1, label='Yes'), choice])
    js("document.querySelector('[aria-label=Terminal]').click()")
    wait("document.querySelectorAll('.reader-question-choice').length===2", timeout=10)
    js("document.querySelector('.reader-question-choice[data-choice=\"2\"]').click()")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not [c for c in state['calls'] if c[0] == 'commit']:
        time.sleep(.03)
    prepared = [c for c in state['calls'] if c[0] == 'prepare'][-1][1]
    assert prepared['question'] == dict(token='a' * 32, choice=2)
    assert [c for c in state['calls'] if c[0] == 'commit']
    wait("document.activeElement?.id==='terminal-text'", timeout=6)


def test_terminal_key_theme_screenshots(phone):
    import base64
    shot = os.environ.get('ORRERY_SHOT_DIR')
    if not shot:
        pytest.skip('set ORRERY_SHOT_DIR to capture the key row frames')
    client, js, wait, state = phone
    Path(shot).mkdir(parents=True, exist_ok=True)
    js("document.querySelector('[aria-label=Terminal]').click()")
    wait("document.querySelectorAll('.terminal-key').length===6")
    for theme in ('dark', 'light'):
        if theme == 'light':
            js("document.querySelector('#mobile-theme').click()")
            wait("document.documentElement.dataset.colorTheme==='light'")
        else:
            wait("document.documentElement.dataset.colorTheme==='dark'")
        js("document.querySelector('.terminal-keys').style.display='none'")
        before = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
        (Path(shot) / ('terminal-keys-before-' + theme + '.png')).write_bytes(base64.b64decode(before['data']))
        js("document.querySelector('.terminal-keys').style.display=''")
        after = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
        (Path(shot) / ('terminal-keys-after-' + theme + '.png')).write_bytes(base64.b64decode(after['data']))


def test_phone_approval_reader_tab_and_terminal_link(phone):
    client, js, wait, state = phone
    state['approval'] = dict(READY_APPROVAL)
    wait("document.querySelector('.reader-question')?.textContent.includes('Approval needed')", timeout=10)
    assert js("document.querySelectorAll('.reader-question-choice').length") == 2
    assert js("document.querySelector('.reader-approval-terminal')") is None
    state['approval'] = dict(state='terminal', title='Bash command', body='', reason='A hook needs confirmation.',
                             message='Approval needs terminal review — the recorded command is unavailable')
    wait("document.querySelector('.reader-question')?.textContent.includes('Approval needs terminal review')", timeout=10)
    assert js("document.querySelector('.reader-approval-terminal')!==null") is True
    js("document.querySelector('.reader-approval-terminal').click()")
    wait("document.querySelector('.reader-approval-terminal')===null")


def test_phone_approval_reader_tab_screenshots(phone):
    import base64
    shot = os.environ.get('ORRERY_SHOT_DIR')
    if not shot:
        pytest.skip('set ORRERY_SHOT_DIR to capture the Reader tab frames')
    client, js, wait, state = phone
    Path(shot).mkdir(parents=True, exist_ok=True)
    state['approval'] = dict(READY_APPROVAL)
    wait("document.querySelector('.reader-question')?.textContent.includes('Approval needed')", timeout=10)
    image = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
    (Path(shot) / 'phone-approval-reader-ready-dark.png').write_bytes(base64.b64decode(image['data']))
    state['approval'] = dict(state='terminal', title='Bash command', body='', reason='A hook needs confirmation.',
                             message='Approval needs terminal review — the recorded command is unavailable')
    wait("document.querySelector('.reader-question')?.textContent.includes('Approval needs terminal review')", timeout=10)
    image = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
    (Path(shot) / 'phone-approval-reader-terminal-dark.png').write_bytes(base64.b64decode(image['data']))


def test_phone_terminal_approval_blocks_generic_send(phone):
    client, js, wait, state = phone
    state['approval'] = dict(state='terminal', title='Bash command', body='', reason='A hook needs confirmation.',
                             message='Approval needs terminal review — the recorded command is unavailable')
    wait("document.querySelector('.reader-question')?.textContent.includes('Approval needs terminal review')", timeout=10)
    js("document.querySelector('#terminal-text').value='typed text';document.querySelector('#terminal-text').dispatchEvent(new Event('input',{bubbles:true}))")
    assert js("document.querySelector('#terminal-review').disabled") is True
    before = len(state['calls'])
    js("document.querySelector('#terminal-review').click()")
    time.sleep(.3)
    assert len([c for c in state['calls'][before:] if c[0] in ('prepare','commit')]) == 0


def test_phone_overlong_approval_shows_reason_and_no_choices(phone):
    client, js, wait, state = phone
    state['approval'] = dict(state='terminal', title='Bash command', body='', reason='A hook needs confirmation.',
                             message='Approval needs terminal review — the command is too long to review here')
    wait("document.querySelector('.reader-question')?.textContent.includes('too long')", timeout=10)
    assert js("document.querySelectorAll('.reader-question-choice').length") == 0
    assert js("document.querySelector('.reader-approval-terminal')!==null") is True
